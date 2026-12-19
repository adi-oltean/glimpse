"""Agent set management with config-hash evaluation caching.

An agent crew is a named configuration of agents + ranking weights.
Evaluations are cached by (candidate_id, agent_name, config_hash)
so changing one agent in a set only re-runs that agent.

Config hash: first 8 chars of MD5 of the agent's YAML content.
"""

import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.config import GLIMPSE_CONFIGS_DIR
from src.candidate_paths import evaluations_dir as _cand_evals_dir

logger = logging.getLogger(__name__)

AGENT_CREWS_DIR = GLIMPSE_CONFIGS_DIR / "agent-crews"
MAX_ACTIVE_SETS = 5


def config_hash(config: dict, blind: bool = True, model: str = "") -> str:
    """8-char MD5 hash of agent config + prompt content + blind + model.

    Includes the actual prompt text (from prompt_path file) so that
    changing a prompt triggers re-evaluation.
    """
    combined = {"config": config, "blind": blind}
    if model:
        combined["model"] = model
    # Include prompt file content in hash if using external prompt
    prompt_path = config.get("prompt_path", "")
    if prompt_path:
        pf = GLIMPSE_CONFIGS_DIR / prompt_path
        if pf.exists():
            combined["prompt_content"] = pf.read_text()
    content = yaml.dump(combined, sort_keys=True)
    return hashlib.md5(content.encode()).hexdigest()[:8]


def _validate_dep_graph(agents: dict[str, dict]) -> None:
    """Validate per-agent `deps` references and reject cycles.

    Each agent may declare a `deps: [agent_name, ...]` field listing other
    agents in the same crew whose output it consumes. The framework forms
    a Merkle DAG from these edges (see plan 18, R1/R3).

    Two failures are rejected at crew load time so they never produce
    runtime confusion:
    - **Missing dep**: an agent declares a dep that doesn't exist in the
      same crew. Raises `ValueError`.
    - **Cycle**: a cycle in the dep graph (including self-loops). Raises
      `ValueError`.

    Cycle detection uses the standard 3-color DFS.
    """
    agent_names = set(agents.keys())
    # First pass: validate all dep references exist
    for name, cfg in agents.items():
        deps = cfg.get("deps", []) if isinstance(cfg, dict) else []
        for dep in deps:
            if dep not in agent_names:
                raise ValueError(
                    f"Agent {name!r} declares dep {dep!r} which is not in "
                    f"the crew. Known agents: {sorted(agent_names)}"
                )

    # Second pass: cycle detection via 3-color DFS
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {name: WHITE for name in agent_names}

    def _dfs(node: str, path: list[str]) -> None:
        color[node] = GRAY
        path.append(node)
        for dep in (agents[node].get("deps", []) if isinstance(agents[node], dict) else []):
            if color[dep] == GRAY:
                cycle = " -> ".join(path[path.index(dep):] + [dep])
                raise ValueError(f"Cycle detected in agent deps: {cycle}")
            if color[dep] == WHITE:
                _dfs(dep, path)
        path.pop()
        color[node] = BLACK

    for name in sorted(agent_names):
        if color[name] == WHITE:
            _dfs(name, [])


class AgentCrew:
    """A named set of agent configs + ranking weights."""

    def __init__(self, data: dict, path: Path | None = None):
        self.name: str = data["name"]
        self.parent: str | None = data.get("parent")
        self.description: str = data.get("description", "")
        self.created_at: str = data.get("created_at", "")
        self.changes: list[str] = data.get("changes", [])
        self.archived: bool = data.get("archived", False)
        self.ranking: dict = data.get("ranking", {})
        self.model: str = data.get("model", "")
        self.agent_models: dict[str, str] = data.get("agent_models", {})
        self.screening: dict = data.get("screening", {})
        # Plan 18 P9 (Q19): name of the aggregator agent whose score/tier
        # the UI shows as the headline. Optional; falls back to None.
        self.primary_aggregator: str | None = data.get("primary_aggregator")
        self.path = path
        self._hashes: dict[str, str] | None = None

        # Load agent configs: crew YAML stores either a list of names
        # (resolved from glimpse-config/agents/) or inline dicts (legacy)
        raw_agents = data.get("agents", {})
        if isinstance(raw_agents, list):
            self.agents = self._load_agents_by_name(raw_agents)
        else:
            self.agents = raw_agents

        # Validate per-agent deps graph (rejects cycles + missing references)
        # See plan 18 R3, F1.
        _validate_dep_graph(self.agents)

        # Normalize: sort each agent's deps in place so the config_hash
        # is order-independent. Without this, [a, b] and [b, a] would
        # produce different config_hashes for the same semantic config.
        for cfg in self.agents.values():
            if isinstance(cfg, dict) and isinstance(cfg.get("deps"), list):
                cfg["deps"] = sorted(cfg["deps"])

    @staticmethod
    def _load_agents_by_name(names: list[str]) -> dict[str, dict]:
        """Load agent configs from glimpse-config/agents/{name}.yaml."""
        agents = {}
        agents_dir = GLIMPSE_CONFIGS_DIR / "agents"
        for name in names:
            agent_path = agents_dir / f"{name}.yaml"
            if agent_path.exists():
                with open(agent_path) as f:
                    cfg = yaml.safe_load(f)
                if cfg:
                    agents[name] = cfg
            else:
                logger.warning("Agent config not found: %s", agent_path)
        return agents

    def model_for_agent(self, agent_name: str) -> str:
        """Get the model for a specific agent. Per-agent override > crew default."""
        return self.agent_models.get(agent_name, self.model)

    def agent_hashes(self) -> dict[str, str]:
        """Compute config hash for each agent. Cached. Includes per-agent model."""
        if self._hashes is None:
            self._hashes = {
                name: config_hash(cfg, model=self.model_for_agent(name))
                for name, cfg in self.agents.items()
            }
        return self._hashes

    def crew_hash(self) -> str:
        """8-char hash of the entire crew configuration.

        Changes when any agent hash, screening config, or ranking config changes.
        Stored in provenance to track exact crew version used for evaluation.
        """
        combined = {
            "name": self.name,
            "agent_hashes": self.agent_hashes(),
            "screening": self.screening,
            "ranking": self.ranking,
        }
        content = yaml.dump(combined, sort_keys=True)
        return hashlib.md5(content.encode()).hexdigest()[:8]

    def screen_agent_names(self) -> list[str]:
        """Agents that run in screening (from screening.agents config)."""
        return self.screening.get("agents", [])

    def eval_agent_names(self) -> list[str]:
        """Agents that run in eval (all agents NOT in screening)."""
        screen_set = set(self.screen_agent_names())
        return [name for name in self.agents if name not in screen_set]

    def screen_reject_below(self) -> float:
        """Score threshold below which candidates are rejected by screening."""
        return self.screening.get("reject_below", 4.0)

    def screen_combine(self) -> str:
        """How to combine multiple screener scores: threshold | average | agent."""
        return self.screening.get("combine", "threshold")

    def eval_path(self, candidate_id: int, agent_name: str) -> Path:
        """Path for a new evaluation file (in crew subdir)."""
        h = self.agent_hashes().get(agent_name, "unknown")
        return _cand_evals_dir(candidate_id) / self.name / f"{agent_name}_{h}.yaml"

    def agent_input_hash(self, agent_name: str,
                         candidate_state: dict | None) -> str | None:
        """Compute the transitive `input_hash` for an agent on a candidate.

        The input_hash captures everything the agent would consume on this
        candidate at this moment in time:

        - This agent's own `config_hash` (which already covers prompt + model)
        - The candidate's resume content hash (`state.txt.hash` and
          `state.md.hash`, if present)
        - For each parent in `deps` (sorted), that parent's stored
          `input_hash` from this candidate's existing eval provenance.
          **Backward compat**: if a parent has no `input_hash` yet (legacy
          pre-F1 provenance) but does have a `config_hash`, that
          `config_hash` is used as the parent identifier instead. The
          cascading-invalidation invariant still holds: when the parent
          re-runs and gets a real `input_hash`, the parent's identifier in
          the child's hash changes, so the child re-runs.

        Returns `None` only if a required parent has no provenance at all
        (neither `input_hash` nor `config_hash`) — the caller treats
        `None` as "can't compute, blocked on parent". Agents with no
        `deps` (the current default) always return a hash.

        See plan 18 R1 for the formal definition.
        """
        own_hash = self.agent_hashes().get(agent_name)
        if own_hash is None:
            return None

        components: list[str] = [f"agent={agent_name}", f"config={own_hash}"]

        # Resume content hash (deterministic per candidate)
        if candidate_state:
            txt_hash = (candidate_state.get("txt") or {}).get("hash", "")
            md_hash = (candidate_state.get("md") or {}).get("hash", "")
            if txt_hash:
                components.append(f"txt={txt_hash}")
            if md_hash:
                components.append(f"md={md_hash}")

        # Transitive parent input_hashes (sorted for determinism)
        deps = (self.agents.get(agent_name, {}) or {}).get("deps", []) or []
        if deps:
            agents_state = (
                ((candidate_state or {}).get("eval", {}) or {})
                .get(self.name, {})
                .get("agents", {})
                or {}
            )
            for dep in sorted(deps):
                dep_prov = agents_state.get(dep) or {}
                # Backward compat: prefer input_hash, fall back to
                # config_hash for legacy parents (pre-F1 provenance).
                dep_id = dep_prov.get("input_hash") or dep_prov.get("config_hash")
                if not dep_id:
                    return None  # blocked on truly missing parent
                components.append(f"dep:{dep}={dep_id}")

        combined = "|".join(components)
        return hashlib.md5(combined.encode()).hexdigest()[:8]

    def agents_needing_eval(self, candidate_id: int) -> list[str]:
        """Return agents that need (re)evaluation. Checks input_hash for staleness."""
        from src.eval_reader import agents_needing_eval as _agents_needing
        return _agents_needing(candidate_id, list(self.agents.keys()),
                               self.agent_hashes(), crew=self.name,
                               crew_obj=self)

    def to_dict(self) -> dict:
        d = {
            "name": self.name,
            "parent": self.parent,
            "description": self.description,
            "created_at": self.created_at,
            "changes": self.changes,
            "archived": self.archived,
            "agents": list(self.agents.keys()),
            "ranking": self.ranking,
        }
        if self.model:
            d["model"] = self.model
        if self.agent_models:
            d["agent_models"] = self.agent_models
        if self.screening:
            d["screening"] = self.screening
        return d

    def save(self) -> Path:
        AGENT_CREWS_DIR.mkdir(parents=True, exist_ok=True)
        path = AGENT_CREWS_DIR / f"{self.name}.yaml"
        with open(path, "w") as f:
            yaml.dump(self.to_dict(), f, default_flow_style=False, sort_keys=False)
        self.path = path
        return path


def load_agent_crew(name: str) -> AgentCrew:
    path = AGENT_CREWS_DIR / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Agent set '{name}' not found at {path}")
    with open(path) as f:
        data = yaml.safe_load(f)
    return AgentCrew(data, path)


def list_agent_crews(include_archived: bool = False) -> list[AgentCrew]:
    if not AGENT_CREWS_DIR.exists():
        return []
    sets = []
    for path in sorted(AGENT_CREWS_DIR.glob("*.yaml")):
        try:
            with open(path) as f:
                data = yaml.safe_load(f)
            s = AgentCrew(data, path)
            if not include_archived and s.archived:
                continue
            sets.append(s)
        except Exception as e:
            logger.warning("Failed to load agent crew %s: %s", path, e)
    return sets


def create_agent_crew(
    name: str,
    agents: dict[str, dict],
    ranking: dict,
    description: str = "",
    parent: str | None = None,
    changes: list[str] | None = None,
    model: str = "",
) -> AgentCrew:
    """Create a new agent crew."""
    active = list_agent_crews()
    if len(active) >= MAX_ACTIVE_SETS:
        raise ValueError(
            f"Max {MAX_ACTIVE_SETS} active sets. Archive one first: "
            + ", ".join(s.name for s in active)
        )

    data = {
        "name": name,
        "parent": parent,
        "description": description,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "changes": changes or [],
        "agents": agents,
        "ranking": ranking,
    }
    if model:
        data["model"] = model
    agent_crew = AgentCrew(data)
    agent_crew.save()
    logger.info("Created agent crew '%s' (parent: %s, model: %s)", name, parent, model or "default")
    return agent_crew


def fork_agent_crew(
    source_name: str,
    new_name: str,
    description: str = "",
    agent_overrides: dict[str, dict] | None = None,
    ranking_overrides: dict | None = None,
    changes: list[str] | None = None,
    model: str = "",
) -> AgentCrew:
    """Fork an existing set, optionally overriding specific agents/ranking/model."""
    source = load_agent_crew(source_name)

    new_agents = dict(source.agents)
    if agent_overrides:
        new_agents.update(agent_overrides)

    new_ranking = dict(source.ranking)
    if ranking_overrides:
        new_ranking.update(ranking_overrides)

    return create_agent_crew(
        name=new_name,
        agents=new_agents,
        ranking=new_ranking,
        description=description,
        parent=source_name,
        model=model or source.model,
        changes=changes,
    )


def archive_agent_crew(name: str) -> None:
    agent_crew = load_agent_crew(name)
    agent_crew.archived = True
    agent_crew.save()
    logger.info("Archived agent crew '%s'", name)


def build_default_crew() -> AgentCrew:
    """Build the default agent crew from current glimpse-config/agents/ and ranking/ files."""
    agents_dir = GLIMPSE_CONFIGS_DIR / "agents"
    ranking_path = GLIMPSE_CONFIGS_DIR / "ranking" / "default.yaml"

    agents = {}
    for path in sorted(agents_dir.glob("*.yaml")):
        with open(path) as f:
            cfg = yaml.safe_load(f)
        if cfg and cfg.get("layer") == "L1":
            agents[cfg["name"]] = cfg

    ranking = {}
    if ranking_path.exists():
        with open(ranking_path) as f:
            ranking = yaml.safe_load(f) or {}

    return create_agent_crew(
        name="v2-default",
        agents=agents,
        ranking=ranking,
        description="Default set from initial agent configs",
    )
