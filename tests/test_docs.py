"""The documentation and the Agent Skill against the code: tables whose rows fit their
header, and examples that load as they are written."""

import re
import tomllib
from pathlib import Path

import pytest
import yaml

from roboloom import agent_skills, init_project, load_config
from roboloom.cli import SESSION_OPERATIONS
from roboloom.config import load_experiment
from roboloom.project import TEMPLATES

REPO = Path(__file__).resolve().parents[1]
SKILL = Path(agent_skills.path())
PAGES = sorted([*(REPO / "docs").rglob("*.md"), *SKILL.rglob("*.md")])
CONFIGURATION = [
    REPO / "docs/ja/reference/configuration/index.md",
    REPO / "docs/en/reference/configuration/index.md",
    SKILL / "references/configuration.md",
]


def _cells(row: str) -> int:
    return len(re.findall(r"(?<!\\)\|", row.strip())) - 1


def test_table_rows_have_the_cells_of_their_header():
    wrong = []
    for page in PAGES:
        fence, table = False, []
        for number, line in enumerate(page.read_text().splitlines(), 1):
            fence ^= line.lstrip().startswith("```")
            if fence or not line.lstrip().startswith("|"):
                table = []
                continue
            table.append(line)
            # a second separator: another table without a blank line before it
            glued = len(table) > 2 and re.fullmatch(r"[\s|:-]+", line)
            if glued or _cells(line) != _cells(table[0]):
                wrong.append(f"{page.relative_to(REPO)}:{number}: {line[:60]}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    "page",
    [
        REPO / "docs/ja/get-started/installation.md",
        REPO / "docs/en/get-started/installation.md",
        SKILL / "references/installation.md",
    ],
    ids=["ja", "en", "skill"],
)
def test_the_installation_pages_name_every_extra(page):
    project = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]
    extras = set(project["optional-dependencies"]) - {"test"}
    assert {e for e in extras if f"`{e}`" not in page.read_text()} == set()


@pytest.mark.parametrize("page", ["cli", "project-layout", "troubleshooting"])
def test_the_skill_names_every_template(page):
    text = (SKILL / f"references/{page}.md").read_text()
    assert {robot for robot in TEMPLATES if f"`{robot}`" not in text} == set()


def test_paths_in_a_policys_arguments_are_absolute():
    """The policy's node runs in a temporary directory and does not find a relative one."""
    argument = re.compile(
        r"""\b(checkpoint|path)\\?["']?: \\?["']?(outputs|data|datasets|\.roboloom)/"""
    )
    pages = [
        *PAGES,
        REPO / "src/roboloom/robots/rakuda2/template/README.md",
        # docstrings: the Python API page of the policies shows them
        *sorted((REPO / "src/roboloom/policy").glob("*.py")),
        *sorted((REPO / "examples/policies").glob("*.py")),
    ]
    wrong = [
        f"{page.relative_to(REPO)}:{number}: {line.strip()}"
        for page in pages
        for number, line in enumerate(page.read_text().splitlines(), 1)
        if argument.search(line)
    ]
    assert not wrong, "\n".join(wrong)


def test_session_operations_in_the_docs_exist():
    for page in PAGES:
        named = re.findall(
            r"(?:^|`|uv run )roboloom session (?:rakuda2 )?([a-z_]+)",
            page.read_text(),
            re.MULTILINE,
        )
        assert set(named) <= set(SESSION_OPERATIONS), page.relative_to(REPO)


@pytest.mark.parametrize("page", CONFIGURATION, ids=["ja", "en", "skill"])
def test_the_experiment_files_of_the_docs_load(page, tmp_path):
    init_project("rakuda2", root=tmp_path)
    robot = tmp_path / "rakuda2"
    leader = robot / "nodes" / "leader_fixed_head.yaml"  # named by the example
    leader.write_text("extends: leader.yaml\n")
    blocks = re.findall(
        r"^```yaml\n(.*?)^```", page.read_text(), re.DOTALL | re.MULTILINE
    )
    base = next(b for b in blocks if yaml.safe_load(b).get("task"))
    child = next(b for b in blocks if yaml.safe_load(b).get("extends") == "drawer.yaml")
    for name, text in (("drawer", base), ("drawer_20000", child)):
        (tmp_path / f"{name}.yaml").write_text(text)
        experiment = load_experiment(tmp_path / f"{name}.yaml")
        cfg = load_config(
            robot / "config.yaml",
            options=experiment.options,
            mock=True,
            experiment=experiment,
        )
        assert cfg.repo_id == "local/rakuda2-drawer"
