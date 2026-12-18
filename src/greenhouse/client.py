"""Greenhouse Harvest v3 API client."""

import asyncio
import logging
import re
from pathlib import Path

import httpx

from src.greenhouse.auth import GreenhouseAuth

logger = logging.getLogger(__name__)

LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"')


class GreenhouseClient:
    """Async client for Greenhouse Harvest v3 API."""

    MAX_IDS_PER_REQUEST = 50
    MAX_RETRIES = 3
    DEFAULT_PER_PAGE = 500

    def __init__(
        self,
        auth: GreenhouseAuth,
        base_url: str = "https://harvest.greenhouse.io/v3",
    ) -> None:
        self._auth = auth
        self._base_url = base_url.rstrip("/")
        self._http_client: httpx.AsyncClient | None = None

    async def _get_http_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=60.0)
        return self._http_client

    async def _request(self, url: str, params: dict | None = None) -> httpx.Response:
        client = await self._get_http_client()

        for attempt in range(self.MAX_RETRIES):
            token = await self._auth.get_token()
            response = await client.get(
                url,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
            )

            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", "5"))
                logger.warning(
                    "Rate limited (429), waiting %ds (attempt %d/%d)",
                    retry_after,
                    attempt + 1,
                    self.MAX_RETRIES,
                )
                await asyncio.sleep(retry_after)
                continue

            if response.status_code == 401 and attempt == 0:
                logger.warning("Got 401, refreshing token")
                self._auth.invalidate_token()
                continue

            response.raise_for_status()
            return response

        raise RuntimeError(f"Request failed after {self.MAX_RETRIES} retries: {url}")

    async def _post(self, url: str, json_body: dict | None = None) -> httpx.Response:
        """POST request with auth and retry."""
        client = await self._get_http_client()
        for attempt in range(self.MAX_RETRIES):
            token = await self._auth.get_token()
            response = await client.post(
                url,
                json=json_body or {},
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", "5"))
                await asyncio.sleep(retry_after)
                continue
            if response.status_code == 401 and attempt == 0:
                self._auth.invalidate_token()
                continue
            return response
        raise RuntimeError(f"POST failed after {self.MAX_RETRIES} retries: {url}")

    async def _v1_post(self, url: str, json_body: dict | None = None) -> httpx.Response:
        """POST to Harvest v1 API using Basic auth + On-Behalf-Of header."""
        import os
        from src.config import DEMO_MODE
        if DEMO_MODE:
            raise RuntimeError("Greenhouse writes are disabled for synthetic profiles")
        from dotenv import load_dotenv
        load_dotenv()
        api_key = os.environ.get("GREENHOUSE_HARVEST_CLIENT_SECRET", "")
        if not api_key:
            raise RuntimeError("GREENHOUSE_HARVEST_CLIENT_SECRET not set in .env")
        user_id = os.environ.get("GREENHOUSE_ON_BEHALF_OF", "").strip()
        if not user_id:
            raise RuntimeError("GREENHOUSE_ON_BEHALF_OF is required for write operations")
        client = await self._get_http_client()
        return await client.post(url, json=json_body or {}, auth=(api_key, ""),
                                  headers={"Content-Type": "application/json",
                                           "On-Behalf-Of": user_id})

    async def reject_application(self, application_id: int) -> dict:
        """Reject an application in Greenhouse. No email. Uses v1 Basic auth."""
        url = f"https://harvest.greenhouse.io/v1/applications/{application_id}/reject"
        resp = await self._v1_post(url, json_body={"send_email": False})
        if not resp.is_success:
            raise RuntimeError(f"GH reject {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.text else {"ok": True}

    async def unreject_application(self, application_id: int) -> dict:
        """Unreject. Uses v1 Basic auth."""
        url = f"https://harvest.greenhouse.io/v1/applications/{application_id}/unreject"
        resp = await self._v1_post(url)
        if not resp.is_success:
            raise RuntimeError(f"GH unreject {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.text else {"ok": True}

    async def advance_application(self, application_id: int) -> dict:
        """Advance to next stage. Uses v1 Basic auth."""
        url = f"https://harvest.greenhouse.io/v1/applications/{application_id}/advance"
        resp = await self._v1_post(url)
        if not resp.is_success:
            raise RuntimeError(f"GH advance {resp.status_code}: {resp.text[:300]}")
        return resp.json() if resp.text else {"ok": True}

    async def _paginate(self, url: str, params: dict | None = None) -> list[dict]:
        """Follow cursor-based pagination via Link header."""
        all_items: list[dict] = []
        current_url = url
        current_params = params

        while True:
            response = await self._request(current_url, current_params)
            items = response.json()
            if isinstance(items, list):
                all_items.extend(items)
            else:
                all_items.append(items)

            link_header = response.headers.get("Link", "")
            match = LINK_NEXT_RE.search(link_header)
            if not match:
                break

            current_url = match.group(1)
            current_params = None  # cursor URL includes all params

        return all_items

    async def get_applications_by_job(self, job_id: int) -> list[dict]:
        """Fetch all applications for a given job ID."""
        url = f"{self._base_url}/applications"
        return await self._paginate(
            url, {"job_ids": str(job_id), "per_page": str(self.DEFAULT_PER_PAGE)}
        )

    async def list_open_jobs(self) -> list[dict]:
        """List all jobs with status=open. Paginated via Link header.

        Each job dict includes id, name, status, departments, offices,
        opened_at, updated_at, notes, custom_fields, etc.
        """
        url = f"{self._base_url}/jobs"
        return await self._paginate(
            url, {"status": "open", "per_page": str(self.DEFAULT_PER_PAGE)}
        )

    async def get_job(self, job_id: int) -> dict:
        """Fetch a single job by ID. Returns the full job object including
        notes (the recruiter-facing JD body) and updated_at."""
        url = f"{self._base_url}/jobs/{job_id}"
        response = await self._request(url)
        return response.json()

    async def get_candidates_by_ids(self, candidate_ids: list[int]) -> list[dict]:
        """Fetch candidates by ID, batching into groups of 50."""
        if not candidate_ids:
            return []

        all_candidates: list[dict] = []
        chunks = [
            candidate_ids[i : i + self.MAX_IDS_PER_REQUEST]
            for i in range(0, len(candidate_ids), self.MAX_IDS_PER_REQUEST)
        ]

        for chunk in chunks:
            ids_str = ",".join(str(cid) for cid in chunk)
            url = f"{self._base_url}/candidates"
            results = await self._paginate(url, {"ids": ids_str})
            all_candidates.extend(results)

        return all_candidates

    async def get_attachments(
        self, candidate_ids: list[int], attachment_type: str = "resume"
    ) -> list[dict]:
        """Fetch attachments (resumes) for candidates, batched."""
        if not candidate_ids:
            return []

        all_attachments: list[dict] = []
        chunks = [
            candidate_ids[i : i + self.MAX_IDS_PER_REQUEST]
            for i in range(0, len(candidate_ids), self.MAX_IDS_PER_REQUEST)
        ]

        for chunk in chunks:
            ids_str = ",".join(str(cid) for cid in chunk)
            url = f"{self._base_url}/attachments"
            results = await self._paginate(
                url, {"candidate_ids": ids_str, "type": attachment_type}
            )
            all_attachments.extend(results)

        return all_attachments

    async def get_rejection_details(self, application_ids: list[int]) -> list[dict]:
        """Fetch rejection details for applications, batched."""
        if not application_ids:
            return []

        all_details: list[dict] = []
        chunks = [
            application_ids[i : i + self.MAX_IDS_PER_REQUEST]
            for i in range(0, len(application_ids), self.MAX_IDS_PER_REQUEST)
        ]

        for chunk in chunks:
            ids_str = ",".join(str(aid) for aid in chunk)
            url = f"{self._base_url}/rejection_details"
            results = await self._paginate(url, {"application_ids": ids_str})
            all_details.extend(results)

        return all_details

    async def get_users_by_ids(self, user_ids: list[int]) -> list[dict]:
        """Fetch users by ID, batched."""
        if not user_ids:
            return []

        all_users: list[dict] = []
        chunks = [
            user_ids[i : i + self.MAX_IDS_PER_REQUEST]
            for i in range(0, len(user_ids), self.MAX_IDS_PER_REQUEST)
        ]

        for chunk in chunks:
            ids_str = ",".join(str(uid) for uid in chunk)
            url = f"{self._base_url}/users"
            results = await self._paginate(url, {"ids": ids_str})
            all_users.extend(results)

        return all_users

    async def download_attachment(self, url: str, dest_path: Path) -> None:
        """Download a file from a signed S3 URL."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        client = await self._get_http_client()

        async with client.stream("GET", url) as response:
            response.raise_for_status()
            with open(dest_path, "wb") as f:
                async for chunk in response.aiter_bytes(8192):
                    f.write(chunk)

        logger.info("Downloaded attachment to %s", dest_path)

    async def close(self) -> None:
        if self._http_client:
            await self._http_client.aclose()
            self._http_client = None
        await self._auth.close()
