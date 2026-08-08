"""Markdown report assembly: header, the (streamed) body, and the token
usage footer -- then persisted to disk.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from backend import config
from backend.agent.lemonade import UsageLedger


def build_header(*, model: str, static_info: dict[str, Any]) -> str:
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    return (
        f"# System State Report\n\n"
        f"| | |\n|---|---|\n"
        f"| Host | `{static_info.get('hostname', 'unknown')}` |\n"
        f"| Kernel | `{static_info.get('kernel', 'unknown')}` |\n"
        f"| OS | {static_info.get('os_pretty', 'unknown')} |\n"
        f"| Model | `{model}` |\n"
        f"| Generated | {now} |\n\n"
        "---\n\n"
    )


def build_token_footer(ledger: UsageLedger) -> str:
    if not ledger.rows:
        return "\n\n---\n\n## Token Usage Estimate\n\n_No usage data recorded._\n"

    lines = [
        "\n\n---\n\n## Token Usage Estimate\n\n",
        "| Stage | Model | Prompt | Completion | Total | Wall |\n",
        "|---|---|---:|---:|---:|---:|\n",
    ]
    for row in ledger.rows:
        stage_label = row.stage.replace("_", " ").title()
        lines.append(
            f"| {stage_label} | `{row.model}` | {row.prompt_tokens:,} | "
            f"{row.completion_tokens:,} | {row.total_tokens:,} | {row.wall_ms / 1000:.0f}s |\n"
        )
    totals = ledger.totals
    lines.append(
        f"| **Total** | | {totals['prompt_tokens']:,} | {totals['completion_tokens']:,} | "
        f"**{totals['total_tokens']:,}** | {totals['wall_ms'] / 1000:.0f}s |\n"
    )
    return "".join(lines)


def save_report(text: str, *, reports_dir: Path | None = None) -> Path:
    directory = reports_dir or config.REPORTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    path = directory / f"{timestamp}.md"
    path.write_text(text)
    return path


def list_reports(*, reports_dir: Path | None = None) -> list[dict[str, Any]]:
    directory = reports_dir or config.REPORTS_DIR
    if not directory.is_dir():
        return []
    out = []
    for entry in sorted(directory.glob("*.md"), reverse=True):
        stat = entry.stat()
        out.append({"id": entry.stem, "path": str(entry), "size_bytes": stat.st_size, "mtime": stat.st_mtime})
    return out


def read_report(report_id: str, *, reports_dir: Path | None = None) -> str | None:
    directory = reports_dir or config.REPORTS_DIR
    # report_id comes straight from the URL path -- must not be usable to
    # escape reports_dir (e.g. "../../etc/passwd"). Restricting to the
    # filename stem and re-deriving the path (rather than joining a raw
    # caller-supplied string) closes that off structurally.
    safe_name = Path(report_id).name
    path = directory / f"{safe_name}.md"
    try:
        resolved = path.resolve()
        if directory.resolve() not in resolved.parents:
            return None
        return resolved.read_text()
    except OSError:
        return None
