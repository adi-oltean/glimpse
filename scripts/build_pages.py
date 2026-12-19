"""Build one self-contained HTML demo using only newly generated fictional data."""

import argparse
import base64
from datetime import date
import gzip
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from scripts.generate_demo import CREW, DEFAULT_COUNT, JOBS, NOTICE, ROOT, generate

FRONTEND = ROOT / "frontend"
STATIC = FRONTEND / "static"
REFERENCE_DATE = date(2026, 12, 18)


def synthetic_dataset(count):
    # Generate before importing any application modules. This sets demo mode and
    # binds the entire pipeline to new, isolated paths, even if .env exists.
    with TemporaryDirectory(prefix="glimpse-pages-") as directory:
        root = Path(directory)
        generate(root, count, REFERENCE_DATE, seed=42)
        from src.eval_reader import load_evaluations, load_scores
        from src.ranking import lexicase_rank, pareto_rank, weighted_average_rank
        from src.search.incremental_index import _add_crew_scores, scatter_axes
        from src.yaml_io import load_yaml

        categories = {job[0]: job[2] for job in JOBS}
        records = {}
        scores = {}
        dims = set()
        for number in range(1, count + 1):
            cid = 1000 + number
            folder = root / "glimpse-data" / "candidates" / str(cid)
            profile = load_yaml((folder / "profile.yaml").read_bytes())
            markdown = (folder / "resume.md").read_text(encoding="utf-8")
            state = load_yaml((folder / "state.yaml").read_bytes())
            evaluations = load_evaluations(cid, CREW, state=state)
            if (profile["id"] != cid or not profile["first_name"].endswith(" Demo")
                    or profile["last_name"] != f"Example-{number:04d}"
                    or profile["email"] != f"sample-{number:04d}@example.invalid"
                    or "synthetic" not in profile["tags"] or NOTICE not in markdown
                    or not evaluations or any(ev["model"] != "simulated" for ev in evaluations)):
                raise ValueError(f"Invalid synthetic record {cid}")
            fields = {"job_categories": [categories[profile["applications"][0]["job_id"]]]}
            _add_crew_scores(fields, state, CREW)
            scores[cid] = load_scores(cid, CREW, state=state)
            dims.update(f"{agent}:{dim}" for agent, values in scores[cid].items() for dim in values)
            records[cid] = dict(profile=profile, markdown=markdown, fields=fields,
                                evaluations=evaluations)
        for entry in weighted_average_rank(scores):
            records[entry["candidate_id"]]["fields"]["wa_score"] = entry["score"]
        for entry in lexicase_rank(scores, seed=42):
            records[entry["candidate_id"]]["fields"]["lx_survival"] = entry["survival_rate"]
        for entry in pareto_rank(scores):
            records[entry["candidate_id"]]["fields"]["pa_layer"] = entry["pareto_layer"]
        return dict(records=list(records.values()), axes=scatter_axes(dims), crew=CREW,
                    as_of=REFERENCE_DATE.isoformat())


def build(output, count=DEFAULT_COUNT):
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new output directory. Existing files are never published.")
    data = synthetic_dataset(count)
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode()
    packed = base64.b64encode(gzip.compress(payload, compresslevel=6, mtime=0)).decode("ascii")
    html = (FRONTEND / "index.html").read_text()
    html = html.replace('<body>', '<body data-demo="true" data-browser="true">')
    html = html.replace('<small>Candidates</small>', '<small>Synthetic demo</small>')
    html = html.replace('<head>', '''<head>
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
  <link rel="icon" href="data:,">''')
    html = re.sub(r'<!-- server navigation -->.*?<!-- end server navigation -->', f'''
      <div class="browser-note"><strong>{count:,} fictional profiles</strong>
        <p>Search, scores and résumés run in your browser. Feedback lasts until you reload.</p>
        <p>Dates move with the demo. Scores are simulated.</p>
      </div>''', html, flags=re.S)
    html = html.replace('Loading candidates...', 'Opening the synthetic demo…')
    style = (STATIC / "style.css").read_text() + (STATIC / "pages.css").read_text()
    html = html.replace('<link rel="stylesheet" href="/static/style.css">', f'<style>{style}</style>')

    def inline(match):
        script = (STATIC / match[1]).read_text()
        if "</script" in script.lower():
            raise ValueError(f"Cannot inline {match[1]}")
        return f"<script>\n{script}\n</script>"

    html = html.replace('<script src="/static/state.js">',
                        f'<script type="application/octet-stream" id="demo-data">{packed}</script>\n'
                        '<script src="/static/pages.js"></script>\n<script src="/static/state.js">')
    html = re.sub(r'<script src="/static/([a-z.]+\.js)"></script>', inline, html)
    if '/static/' in html or 'href="/status"' in html or 'id="demo-data"' not in html:
        raise ValueError("Unexpected frontend layout. Check standalone assets and navigation.")
    licenses = (ROOT / "LICENSE").read_text() + "\n" + (STATIC / "marked.LICENSE.md").read_text()
    html = html.replace('</body>', f'<script type="text/plain" id="licenses">{licenses}</script>\n</body>')
    output.mkdir(parents=True)
    (output / "index.html").write_text(html, encoding="utf-8")
    (output / ".nojekyll").touch()
    print(f"Built {output / 'index.html'} ({len(html.encode()) / 1_000_000:.1f} MB)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist/pages"))
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    args = parser.parse_args()
    build(args.output, args.count)
