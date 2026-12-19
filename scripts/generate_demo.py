"""Create two standalone example trees. No input datasets or services are used."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
import os
from pathlib import Path
from random import Random

import yaml

ROOT = Path(__file__).resolve().parents[1]
CREW = "v2-default"

# The IDs belong only to these fixtures. Each row defines a role and its project.
JOBS = (
    (101, "software-engineer", "software", "Software Engineer",
     ["Python", "SQL", "Redis"], "Built a replay tool for delayed queue messages",
     "Reduce duplicate work in a batch scheduler and test retries."),
    (102, "electrical-engineer", "electrical", "Electrical Engineer",
     ["FPGA", "Verilog", "SPI"], "Designed a loopback fixture for a sensor board",
     "Develop board tests and diagnose signal integrity problems."),
    (103, "power-electrical-engineer", "power", "Power Electronics Engineer",
     ["SPICE", "PCB", "DC-DC"], "Simulated load changes on a converter prototype",
     "Design and validate efficient power converters for field instruments."),
)
DIMENSIONS = {
    "screener-fit": ("role_fit", "Match the stated skills to the job requirements."),
    "screener-quality": ("specificity", "Check for concrete outcomes and supporting evidence."),
    "advocate-work-history": ("delivery", "Identify evidence of delivering working systems."),
    "advocate-education": ("learning", "Consider practical learning and coursework equally."),
    "advocate-projects": ("ownership", "Identify the contribution made to the project."),
}
JUDGE = "composite-llm-judge"
MEAN = "composite-weighted-mean"


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


def write_config(config):
    for jid, name, category, title, skills, _, description in JOBS:
        dump(config / "jobs" / f"{name}.yaml",
             dict(name=name, category=category, greenhouse_job_ids=[jid],
                  description=f"{title}. {description}", requirements=skills))
    agents = config / "agents"
    agents.mkdir()
    for name, (dimension, description) in DIMENSIONS.items():
        prompt = f"agents/{name}.prompt.md"
        (config / prompt).write_text(
            f"{description} Note any mismatch and missing evidence. "
            "Use only job-related evidence and disregard personal details.\n"
            "Requirements\n{job_requirements}\nDimensions\n{dimensions}\n"
        )
        dump(agents / f"{name}.yaml", {
            "name": name, "type": "adversarial" if name.startswith("screener") else "advocate",
            "layer": "L1", "prompt_path": prompt,
            "scoring": {"dimensions": [{"name": dimension, "weight": 1, "description": description}]},
        })
    weights = {name: 1 for name in DIMENSIONS}
    dump(agents / f"{MEAN}.yaml", dict(name=MEAN, type="aggregator", deps=list(weights),
                                        aggregation="weighted_average", weights=weights))
    (agents / f"{JUDGE}.prompt.md").write_text(
        "Summarize the fictional exercise using only the supplied evidence.\n"
        "{l1_evaluations}\n{detector_findings}\n")
    dump(agents / f"{JUDGE}.yaml", dict(name=JUDGE, type="aggregator", deps=list(weights),
                                         aggregation="llm_judge", prompt_path=f"agents/{JUDGE}.prompt.md"))
    dump(config / "agent-crews" / f"{CREW}.yaml", {
        "name": CREW, "description": "Generated exercise with simulated scores",
        "model": "demo-sonnet", "agent_models": {"advocate-work-history": "demo-opus"},
        "agents": [*weights, MEAN, JUDGE], "primary_aggregator": JUDGE,
        "screening": {"agents": ["screener-fit"], "reject_below": 5.0},
        "ranking": {"agent_weights": weights},
    })
    dump(config / "ranking" / "default.yaml", {"agent_weights": weights})


def tier(score):
    if score >= 8:
        return "top"
    if score >= 7:
        return "above_average"
    if score >= 5:
        return "average"
    return "below_average"


def write_candidate(data, crew, number, as_of, rng):
    from src.pipeline_state import compute_index_hash, _hash_text

    cid = 1000 + number
    folder = data / "candidates" / str(cid)
    jid, job, category, title, skills, project, _ = JOBS[(number - 1) % len(JOBS)]
    first = ("Rowan", "Sunny", "Robin", "River", "Sage", "Indigo", "Ash", "Sky")[(number - 1) % 8]
    last = f"Example-{number:02}"
    employer = f"Example Workshop {number % 5 + 1}"
    school = f"Example Technical College {number % 4 + 1}"
    applied = datetime.combine(as_of, time.min, timezone.utc) - timedelta(days=number * 7 % 106)
    stamp = applied.isoformat()
    rejected, intern = number % 7 == 0, number % 8 == 0
    application = dict(id=2000 + number, job_id=jid, created_at=stamp, updated_at=stamp,
                       stage_name="Review", status="rejected" if rejected else "in_process")
    if rejected:
        application.update(rejected_at=stamp, rejected_by="Demo Reviewer")
    result = f"{project}. Documented {rng.randint(4, 32)} test cases."
    profile = dict(id=cid, first_name=first, last_name=last, title=title,
                   email=f"sample-{number:02}@example.invalid", company=employer,
                   skills=skills, headline=project, companies=[employer], schools=[school],
                   synced_at=stamp, applications=[application], tags=["intern"] if intern else [])
    dump(folder / "profile.yaml", profile)
    md = (f"# {first} {last}\n\n{title} · Synthetic profile\n\n## Experience\n\n"
          f"**{employer}**\n\n{result}\n\n## Tools\n\n{', '.join(skills)}\n\n"
          f"## Education\n\n{school} — {category} lab\n")
    txt = md.replace("#", "").replace("**", "")
    (folder / "resume.md").write_text(md)
    (folder / "resume.txt").write_text(txt)
    agents = {}
    ev = dict(ok=True, at=stamp, crew_hash=crew.crew_hash(), agents=agents)
    state = {"gh": dict(ok=True, at=stamp, is_rejected_all=rejected),
             "txt": dict(ok=True, at=stamp, hash=_hash_text(txt)),
             "md": dict(ok=True, at=stamp, hash=_hash_text(md)),
             "enrich": dict(ok=True, at=stamp), "eval": {crew.name: ev}}
    base = rng.uniform(4, 9)

    def score():
        return round(min(10, base + rng.uniform(-1.4, 1.4)), 1)

    for name, agent in crew.agents.items():
        if name in DIMENSIONS:
            scores = {DIMENSIONS[name][0]: score()}
            overall = next(iter(scores.values()))
        elif name == MEAN:
            overall = round(sum(agents[n]["overall_score"] for n in DIMENSIONS) / len(DIMENSIONS), 2)
            scores = {"mean": overall}
        else:
            scores = {axis: score() for axis in ("fit", "smart", "hardworking", "trust")}
            overall = scores["fit"]
        digest = crew.agent_input_hash(name, state)
        if not digest:
            raise ValueError(f"Unresolved dependencies for {name}")
        path = f"evaluations/{crew.name}/{name}/{digest}.yaml"
        prov = dict(input_hash=digest, config_hash=crew.agent_hashes()[name], output_path=path,
                    at=stamp, model="simulated", scores=scores, overall_score=overall,
                    brief=f"Simulated review for {job}. {result}")
        if name == JUDGE:
            prov["confidences"] = {axis: round(rng.uniform(.5, .95), 2) for axis in scores}
        agents[name] = prov
        dump(folder / path, dict(candidate_id=cid, agent_name=name, agent_type=agent["type"],
                                 layer=agent.get("layer", "L2"), evaluated_at=stamp,
                                 justifications={key: f"Generated example. {result}" for key in scores},
                                 **prov))
    ev.update(score=agents[JUDGE]["overall_score"], tier=tier(agents[JUDGE]["overall_score"]))
    for stage in ("pre-screen", "screen"):
        value = agents["screener-fit"]["overall_score"]
        state[stage] = {crew.name: dict(ok=True, at=stamp, score=value, tier=tier(value),
                                        agents={"screener-fit": agents["screener-fit"].copy()})}
    state["index_hash"] = compute_index_hash(state)
    dump(folder / "state.yaml", state)


def generate(output, count, as_of, seed):
    if not 1 <= count <= 500:
        raise ValueError("Choose between 1 and 500 profiles")
    config = output / "glimpse-config"
    data = output / "glimpse-data"
    for folder in (config, data):
        if folder.exists() or folder.is_symlink():
            raise FileExistsError(f"Refusing to overwrite {folder}. Choose a new output directory.")
    config.mkdir(parents=True)
    data.mkdir()
    os.environ.update(
        GLIMPSE_DEMO="1",
        GLIMPSE_CONFIGS_DIR=str(config),
        GLIMPSE_DATA_DIR=str(data),
    )
    from src.agent_crews import load_agent_crew
    from src.config import GLIMPSE_CONFIGS_DIR, GLIMPSE_DATA_DIR
    if (GLIMPSE_CONFIGS_DIR, GLIMPSE_DATA_DIR) != (config.resolve(), data.resolve()):
        raise RuntimeError("Run the generator in a fresh Python process")
    write_config(config)
    crew = load_agent_crew(CREW)
    rng = Random(seed)
    for i in range(1, count + 1):
        write_candidate(data, crew, i, as_of, rng)
    for folder, description in ((config, "Example jobs, prompts and scoring rules"),
                                (data, f"{count} fictional profiles with simulated evaluations")):
        (folder / ".synthetic").write_text("Generated demonstration only\n")
        (folder / "LICENSE").write_bytes((ROOT / "LICENSE").read_bytes())
        (folder / ".gitignore").write_text(
            ".env*\n*.sock\n*.msgpack\n*.lock\nlogs/\nrankings/\nscatter/\n*.log\n*.pdf\n"
            "*.docx\n*.jsonl\nannotations*\nfeedback*\npreferences*\nagent_feedback*\n")
        (folder / "README.md").write_text(
            f"# {folder.name}\n\n{description} for the Glimpse demo. "
            "Every record was generated from scratch. Keep private inputs in a separate location.\n\n"
            f"Regenerate from the application repository with "
            f"\x60python -m scripts.generate_demo --output example --as-of {as_of} "
            f"--count {count} --seed {seed}\x60. See the application README for setup.\n\n"
            "The example is distributed under the [MIT License](LICENSE).\n")
    print(f"Created {config} and {data} with {count} synthetic profiles")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".demo"))
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(timezone.utc).date())
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    try:
        generate(args.output.resolve(), args.count, args.as_of, args.seed)
    except (FileExistsError, ValueError) as exc:
        parser.error(str(exc))
