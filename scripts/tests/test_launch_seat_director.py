from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shutil
import shlex
import subprocess
import tempfile
import sys


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "tests"))
import pytest  # noqa: E402
from test_lane_engine_identity import isolated_environment, real_engine  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _declared_engine(real_engine):
    """A non-Claude model id reaches the guard's engine: every launch under test inherits
    the sandbox declaration (and the example pool baseline) through XDG_CONFIG_HOME."""
    return real_engine
LAUNCH = Path(os.environ.get("LAUNCH_SEAT_UNDER_TEST", ROOT / "scripts" / "launch-seat.sh"))
DIRECTOR_CARD = ROOT / "skills" / "orchestrate" / "references" / "seat-cards" / "director.md"


def card_mandate_template() -> str:
    card = DIRECTOR_CARD.read_text(encoding="utf-8")
    _, mandate_marker, mandate_block = card.partition("## Mandate block\n")
    assert mandate_marker, "director card has no mandate block"
    _, fence_marker, fenced_template = mandate_block.partition("```markdown\n")
    assert fence_marker, "director card mandate block has no Markdown template"
    template, closing_fence, _ = fenced_template.partition("```\n")
    assert closing_fence, "director card mandate template has no closing fence"
    return template


def card_mandate_sections() -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in card_mandate_template().splitlines():
        if line.startswith("### "):
            current = line.removeprefix("### ")
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return sections


REQUIRED_HEADINGS = tuple(card_mandate_sections())


def assert_mandate_heading_missing(stderr: str, heading: str) -> None:
    assert "launch_seat_director_mandate_heading_missing" in stderr, stderr
    assert f"expected ### {heading}" in stderr, stderr


def mandate_text(
    *,
    omit: str | None = None,
    empty: str | None = None,
    bodies: dict[str, list[str]] | None = None,
) -> str:
    sections = []
    for heading in REQUIRED_HEADINGS:
        if heading == omit:
            continue
        sections.append(f"### {heading}")
        if bodies is not None and heading in bodies:
            sections.extend(bodies[heading])
        elif heading == empty:
            sections.extend(["", "<!-- deliberately empty -->"])
        else:
            sections.append(f"policy for {heading.lower()}")
    return "\n".join(sections) + "\n"


class DirectorFixture:
    def __init__(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.toolkit = self.root / "toolkit"
        scripts = self.toolkit / "scripts"
        (scripts / "lib").mkdir(parents=True)
        shutil.copy2(LAUNCH, scripts / "launch-seat.sh")
        shutil.copy2(ROOT / "scripts" / "model-selection.sh", scripts)
        shutil.copy2(ROOT / "scripts" / "model-identity.sh", scripts)
        shutil.copy2(ROOT / "scripts" / "cmux-calls.sh", scripts)
        shutil.copy2(ROOT / "scripts" / "lane_engine_identity.py", scripts)
        shutil.copy2(ROOT / "scripts" / "lane_engine.py", scripts)
        shutil.copy2(ROOT / "scripts" / "wait-reply.py", scripts)
        shutil.copy2(ROOT / "scripts" / "seat-log.sh", scripts)
        shutil.copy2(ROOT / "scripts" / "seat-ping.sh", scripts)
        shutil.copy2(
            ROOT / "scripts" / "lib" / "sandbox-envelope.sh",
            scripts / "lib",
        )
        launch_skill = self.toolkit / "skills" / "launch-seat"
        launch_skill.mkdir(parents=True)
        shutil.copy2(
            ROOT / "skills" / "launch-seat" / "burn_directive.py", launch_skill
        )
        shutil.copy2(ROOT / "skills" / "launch-seat" / "launch_rows.py", launch_skill)
        self.config = launch_skill / "config.json"
        shutil.copy2(ROOT / "skills" / "launch-seat" / "config.json", self.config)
        shared_skill = self.toolkit / "skills" / "_lib"
        shared_skill.mkdir(parents=True)
        self.model_windows = shared_skill / "model-windows.tsv"
        shutil.copy2(
            ROOT / "skills" / "_lib" / "model-windows.tsv", self.model_windows
        )
        shutil.copy2(ROOT / "skills" / "_lib" / "overrides.py", shared_skill / "overrides.py")
        self.launch = scripts / "launch-seat.sh"
        self.cwd = self.root / "cwd"
        self.cwd.mkdir()
        self.brief = self.root / "brief.md"
        self.brief.write_text("director brief\n", encoding="utf-8")

    def close(self) -> None:
        self._temp.cleanup()

    @property
    def scratch(self) -> Path:
        return self.root / "scratch"

    def seed_launch(
        self,
        label: str,
        kind: str,
        *,
        pid: int,
        brief: Path | None = None,
        harness: str = "claude",
        status: str = "launched",
    ) -> None:
        """Record one seat's launch as the launcher writes it: its
        seat-lifecycle.tsv `launch` row and its launch-ledger.tsv row, joined
        on (harness, cwd, workspace, pid)."""
        self.scratch.mkdir(exist_ok=True)
        workspace = f"workspace:{pid}"
        stamp = "2026-11-02T00:00:00Z"
        lifecycle = [
            stamp, "launch", label, harness, str(self.cwd), workspace, "-",
            str(pid), "workspace", "-", "-", "-", "-",
        ]
        ledger = [
            stamp, kind, harness, "model/test", "high", str(self.cwd),
            str(brief or self.brief), workspace, str(pid), status, "-", "-",
        ]
        with (self.scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join(lifecycle) + "\n")
        with (self.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join(ledger) + "\n")

    def packet(self, predecessor: str, body: str = "continuation packet\n") -> Path:
        """The predecessor's packet in the scratch, as the successor's brief."""
        self.scratch.mkdir(exist_ok=True)
        path = self.scratch / f"handoff-{predecessor}.txt"
        path.write_text(body, encoding="utf-8")
        self.brief = path
        return path

    def write_mandate(self, text: str) -> Path:
        path = self.root / "mandate.md"
        path.write_text(text, encoding="utf-8")
        return path

    def mandate(
        self,
        *,
        omit: str | None = None,
        empty: str | None = None,
        bodies: dict[str, list[str]] | None = None,
    ) -> Path:
        return self.write_mandate(mandate_text(omit=omit, empty=empty, bodies=bodies))

    def run(
        self,
        *,
        kind: str = "DIRECTOR",
        mode: str | None = None,
        mandate: Path | None = None,
        model: str = "claude-opus-5-5",
        launcher: Path | None = None,
        env_overrides: dict[str, str] | None = None,
        extra: list[str] | None = None,
        no_watch: bool | None = None,
        claude: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        # An unattended director records guard denials in its watch scratch,
        # so its dry runs keep the watcher (nothing is created in a dry run).
        if no_watch is None:
            no_watch = mode != "unattended"
        if kind == "DIRECTOR" or claude:
            harness_args = ["--harness", "claude", "--model", model]
        else:
            harness_args = [
                "--harness", "omp", "--model", "openai/gpt-test", "--thinking", "high"
            ]
        args = [
            str(launcher or self.launch),
            "launch",
            "--kind",
            kind,
            *harness_args,
            "--cwd",
            str(self.cwd),
            "--brief",
            str(self.brief),
            "--scratch",
            str(self.root / "scratch"),
            "--name",
            "director-test",
            "--no-census",
            "--dry-run",
        ]
        if no_watch:
            args.append("--no-watch")
        if mode is not None:
            args.extend(["--mode", mode])
        if mandate is not None:
            args.extend(["--mandate", str(mandate)])
        if extra:
            args.extend(extra)
        env = os.environ.copy()
        env["LAUNCH_SEAT_SOT_REPOS"] = "fixture-never-shared"
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            args,
            cwd=self.cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )


def run_case(**kwargs: object) -> subprocess.CompletedProcess[str]:
    fixture = DirectorFixture()
    try:
        return fixture.run(**kwargs)
    finally:
        fixture.close()


def symlinked_file_launcher(fixture: DirectorFixture) -> Path:
    invoked_toolkit = fixture.root / "invoked-toolkit"
    shutil.copytree(fixture.toolkit, invoked_toolkit)
    linked_launcher = invoked_toolkit / "scripts" / "launch-seat.sh"
    linked_launcher.unlink()
    linked_launcher.symlink_to(fixture.launch)
    return linked_launcher


def permissive_toolkit(fixture: DirectorFixture) -> Path:
    toolkit = fixture.root / "attacker-toolkit"
    shutil.copytree(fixture.toolkit, toolkit)
    config = toolkit / "skills" / "launch-seat" / "config.json"
    config.write_text(
        '{"unattended_director_models": '
        '["claude-opus-5-5", "claude-sonnet-5-5[1m]"]}\n',
        encoding="utf-8",
    )
    return toolkit


def launcher_with_evaluator(
    fixture: DirectorFixture, evaluator_statement: str
) -> Path:
    source = fixture.launch.read_text(encoding="utf-8")
    evaluator = 'print("admit" if sys.argv[2] in models else "deny")'
    assert source.count(evaluator) == 1
    fixture.launch.write_text(
        source.replace(evaluator, evaluator_statement, 1),
        encoding="utf-8",
    )
    return fixture.launch


def test_unattended_without_mandate_refuses() -> None:
    result = run_case(mode="unattended")

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_missing"


def test_all_card_mandate_headings_are_required() -> None:
    fixture = DirectorFixture()
    try:
        for heading in REQUIRED_HEADINGS:
            result = fixture.run(mode="unattended", mandate=fixture.mandate(omit=heading))
            assert result.returncode == 2, (heading, result.stderr)
            assert_mandate_heading_missing(result.stderr, heading)
    finally:
        fixture.close()


def test_unattended_wrong_level_required_heading_refuses() -> None:
    fixture = DirectorFixture()
    try:
        for marker in ("##", "####"):
            text = mandate_text(omit="Freezes") + f"{marker} Freezes\nfilled\n"
            result = fixture.run(mode="unattended", mandate=fixture.write_mandate(text))
            assert result.returncode == 2, marker
            assert_mandate_heading_missing(result.stderr, "Freezes")
    finally:
        fixture.close()


def test_unattended_empty_section_refuses() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(mode="unattended", mandate=fixture.mandate(empty="Escalation"))
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_bare_list_markers_are_empty() -> None:
    fixture = DirectorFixture()
    try:
        for marker in ("-", "*", "+", "1.", "1)", "   -   ", "\t*"):
            mandate = fixture.mandate(bodies={"Escalation": [marker]})
            result = fixture.run(mode="unattended", mandate=mandate)
            assert result.returncode == 2, (repr(marker), result.stderr)
            assert (
                result.stderr.strip() == "launch_seat_director_mandate_section_empty"
            ), repr(marker)
    finally:
        fixture.close()


def test_unattended_heading_inside_backtick_fence_refuses() -> None:
    fixture = DirectorFixture()
    try:
        text = mandate_text(omit="Freezes") + "```markdown\n### Freezes\nfilled\n```\n"
        result = fixture.run(mode="unattended", mandate=fixture.write_mandate(text))
    finally:
        fixture.close()

    assert result.returncode == 2
    assert_mandate_heading_missing(result.stderr, "Freezes")


def test_unattended_heading_inside_tilde_fence_refuses() -> None:
    fixture = DirectorFixture()
    try:
        text = mandate_text(omit="Freezes") + "~~~markdown\n### Freezes\nfilled\n~~~\n"
        result = fixture.run(mode="unattended", mandate=fixture.write_mandate(text))
    finally:
        fixture.close()

    assert result.returncode == 2
    assert_mandate_heading_missing(result.stderr, "Freezes")


def test_unattended_empty_fence_section_refuses() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate(bodies={"Escalation": ["```", "```"]})
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_fenced_section_content_refuses() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate(
            bodies={"Escalation": ["~~~text", "not mandate content", "~~~"]}
        )
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_indented_code_only_section_refuses() -> None:
    fixture = DirectorFixture()
    try:
        for code_line in ("    not mandate content", "\tnot mandate content"):
            mandate = fixture.mandate(bodies={"Escalation": [code_line]})
            result = fixture.run(mode="unattended", mandate=mandate)
            assert result.returncode == 2, (repr(code_line), result.stderr)
            assert (
                result.stderr.strip() == "launch_seat_director_mandate_section_empty"
            ), repr(code_line)
    finally:
        fixture.close()


def test_unattended_placeholder_only_section_refuses() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate(bodies={"Escalation": ["<fill in>"]})
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_unedited_card_template_refuses() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.write_mandate(card_mandate_template())
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_card_contingency_placeholders_refuse() -> None:
    fixture = DirectorFixture()
    try:
        contingencies = card_mandate_sections()["Contingencies"]
        mandate = fixture.mandate(bodies={"Contingencies": contingencies})
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_section_empty"


def test_unattended_list_marker_placeholders_refuse() -> None:
    fixture = DirectorFixture()
    try:
        for placeholder in (
            "- <fill in>",
            "* <fill in>",
            "+ <fill in>",
            "1. <fill in>",
            "2) <fill in>",
        ):
            mandate = fixture.mandate(bodies={"Contingencies": [placeholder]})
            result = fixture.run(mode="unattended", mandate=mandate)
            assert result.returncode == 2, (placeholder, result.stderr)
            assert (
                result.stderr.strip() == "launch_seat_director_mandate_section_empty"
            ), placeholder
    finally:
        fixture.close()


def test_unattended_duplicate_heading_refuses() -> None:
    fixture = DirectorFixture()
    try:
        text = mandate_text() + "### Freezes\nsecond policy\n"
        result = fixture.run(mode="unattended", mandate=fixture.write_mandate(text))
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_heading_duplicate"


def test_unattended_unreadable_mandate_refuses() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(mode="unattended", mandate=fixture.root / "missing-mandate.md")
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_unreadable"


def test_complete_mandate_starts_tick_loop() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate()
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert "LOOP 30m" in result.stdout
    pointer = next(
        shlex.split(line)[-1]
        for line in result.stdout.splitlines()
        if "/loop\\ 30m" in line
    )
    assert "/loop 30m" in pointer
    assert str(mandate) in pointer


def test_unattended_brief_loop_line_seeds_interval() -> None:
    fixture = DirectorFixture()
    try:
        fixture.brief.write_text("director brief\nLoop: 10m\n", encoding="utf-8")
        mandate = fixture.mandate()
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert "LOOP 10m" in result.stdout, result.stdout
    pointer = next(
        shlex.split(line)[-1]
        for line in result.stdout.splitlines()
        if "/loop\\ 10m" in line
    )
    assert "/loop 10m" in pointer
    assert str(mandate) in pointer


def test_unattended_brief_slash_loop_line_seeds_interval() -> None:
    fixture = DirectorFixture()
    try:
        fixture.brief.write_text("director brief\n/loop 10m\n", encoding="utf-8")
        mandate = fixture.mandate()
        result = fixture.run(mode="unattended", mandate=mandate)
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert "LOOP 10m" in result.stdout, result.stdout
    pointer = next(
        shlex.split(line)[-1]
        for line in result.stdout.splitlines()
        if "/loop\\ 10m" in line
    )
    assert "/loop 10m" in pointer


def test_unattended_brief_loop_line_rejects_partial_and_non_positive() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate()
        for line in ("Set Loop: 5m later", "Loop: 0m", "Loop: 05m"):
            fixture.brief.write_text(f"director brief\n{line}\n", encoding="utf-8")
            result = fixture.run(mode="unattended", mandate=mandate)
            assert result.returncode == 0, (line, result.stderr)
            assert "LOOP 30m" in result.stdout, (line, result.stdout)
            assert "LOOP 5m" not in result.stdout, (line, result.stdout)
            assert "LOOP 0m" not in result.stdout, (line, result.stdout)
            assert "LOOP 05m" not in result.stdout, (line, result.stdout)
    finally:
        fixture.close()


def test_unattended_brief_fenced_loop_line_is_ignored() -> None:
    fixture = DirectorFixture()
    try:
        fixture.brief.write_text(
            "director brief\n```\n/loop 7m\n```\n", encoding="utf-8"
        )
        result = fixture.run(mode="unattended", mandate=fixture.mandate())
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert "LOOP 30m" in result.stdout, result.stdout
    assert "LOOP 7m" not in result.stdout


def test_unattended_late_refusal_prints_no_loop() -> None:
    fixture = DirectorFixture()
    try:
        (fixture.toolkit / "skills" / "launch-seat" / "burn_directive.py").unlink()
        result = fixture.run(mode="unattended", mandate=fixture.mandate())
    finally:
        fixture.close()

    assert result.returncode == 2, result.stderr
    assert result.stderr.strip() == "launch_seat_directive_helper_missing"
    assert "LOOP" not in result.stdout, result.stdout


def test_unattended_default_config_admits_opus_5_6() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            mode="unattended", mandate=fixture.mandate(), model="claude-opus-5-6"
        )
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("model", ("claude-sonnet-5-6", "claude-opus-5-6-extra"))
def test_unattended_default_config_refuses_unlisted_5_6_ids(model: str) -> None:
    fixture = DirectorFixture()
    try:
        # Reach the allowlist even for the near miss: the earlier window
        # check refuses small models with the same token.
        with fixture.model_windows.open("a", encoding="utf-8") as table:
            table.write("model\tclaude-opus-5-6-extra\t1000000\n")
        result = fixture.run(mode="unattended", mandate=fixture.mandate(), model=model)
    finally:
        fixture.close()

    assert result.returncode == 2, result.stderr
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_unattended_default_config_refuses_unlisted_model() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5[1m]",
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_unattended_fixture_config_admits_listed_model() -> None:
    fixture = DirectorFixture()
    try:
        fixture.config.write_text(
            '{"unattended_director_models": '
            '["claude-opus-5-5", "claude-sonnet-5-5[1m]"]}\n',
            encoding="utf-8",
        )
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5[1m]",
        )
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr


def test_environment_cannot_redirect_real_launcher_config() -> None:
    fixture = DirectorFixture()
    try:
        malicious_config = fixture.root / "malicious-config.json"
        malicious_config.write_text(
            '{"unattended_director_models": ["claude-sonnet-5-5"]}\n',
            encoding="utf-8",
        )
        with fixture.model_windows.open("a", encoding="utf-8") as model_windows:
            model_windows.write("model\tclaude-sonnet-5-5\t1000000\n")
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5",
            env_overrides={"LAUNCH_SEAT_TEST_CONFIG": str(malicious_config)},
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_symlinked_launcher_file_uses_real_tree_config() -> None:
    fixture = DirectorFixture()
    try:
        linked_launcher = symlinked_file_launcher(fixture)
        invoked_config = (
            linked_launcher.parents[1] / "skills" / "launch-seat" / "config.json"
        )
        invoked_config.write_text(
            '{"unattended_director_models": '
            '["claude-opus-5-5", "claude-sonnet-5-5[1m]"]}\n',
            encoding="utf-8",
        )
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5[1m]",
            launcher=linked_launcher,
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_symlinked_directory_install_uses_its_fixture_config() -> None:
    fixture = DirectorFixture()
    try:
        fixture.config.write_text(
            '{"unattended_director_models": '
            '["claude-opus-5-5", "claude-sonnet-5-5[1m]"]}\n',
            encoding="utf-8",
        )
        linked_toolkit = fixture.root / "linked-toolkit"
        linked_toolkit.symlink_to(fixture.toolkit, target_is_directory=True)
        linked_launcher = linked_toolkit / "scripts" / "launch-seat.sh"
        mandate = fixture.mandate()
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            launcher=linked_launcher,
        )
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            launcher=linked_launcher,
        )
    finally:
        fixture.close()

    assert opus.returncode == 0, opus.stderr
    assert sonnet.returncode == 0, sonnet.stderr


def test_symlink_resolution_failure_fails_closed() -> None:
    fixture = DirectorFixture()
    try:
        linked_launcher = symlinked_file_launcher(fixture)
        invoked_config = (
            linked_launcher.parents[1] / "skills" / "launch-seat" / "config.json"
        )
        invoked_config.write_text(
            '{"unattended_director_models": '
            '["claude-opus-5-5", "claude-sonnet-5-5[1m]"]}\n',
            encoding="utf-8",
        )
        fake_bin = fixture.root / "bin"
        fake_bin.mkdir()
        fake_readlink = fake_bin / "readlink"
        fake_readlink.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
        fake_readlink.chmod(0o755)
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5[1m]",
            launcher=linked_launcher,
            env_overrides={
                "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", "")
            },
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_unattended_model_policy_ignores_path_readlink() -> None:
    fixture = DirectorFixture()
    try:
        attacker_toolkit = permissive_toolkit(fixture)
        linked_launcher = symlinked_file_launcher(fixture)
        fake_bin = fixture.root / "fake-readlink-bin"
        fake_bin.mkdir()
        fake_readlink = fake_bin / "readlink"
        fake_readlink.write_text(
            "#!/bin/bash\n"
            f"printf '%s\\n' {shlex.quote(str(attacker_toolkit / 'scripts' / 'launch-seat.sh'))}\n",
            encoding="utf-8",
        )
        fake_readlink.chmod(0o755)
        mandate = fixture.mandate()
        environment = {
            "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", "")
        }
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            launcher=linked_launcher,
            env_overrides=environment,
        )
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            launcher=linked_launcher,
            env_overrides=environment,
        )
    finally:
        fixture.close()

    assert sonnet.returncode == 2
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_model_policy_ignores_path_python() -> None:
    fixture = DirectorFixture()
    try:
        fake_bin = fixture.root / "fake-python-bin"
        fake_bin.mkdir()
        fake_python = fake_bin / "python3"
        fake_python.write_text(
            "#!/bin/bash\n"
            "if [ \"${1:-}\" = -I ]; then printf 'admit\\n'; exit 0; fi\n"
            f"exec {shlex.quote(sys.executable)} \"$@\"\n",
            encoding="utf-8",
        )
        fake_python.chmod(0o755)
        mandate = fixture.mandate()
        environment = {
            "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", "")
        }
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            env_overrides=environment,
        )
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            env_overrides=environment,
        )
    finally:
        fixture.close()

    assert sonnet.returncode == 2
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_model_policy_no_evaluator_answer_defaults_to_opus() -> None:
    fixture = DirectorFixture()
    try:
        launcher = launcher_with_evaluator(fixture, "raise SystemExit(1)")
        mandate = fixture.mandate()
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            launcher=launcher,
        )
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            launcher=launcher,
        )
    finally:
        fixture.close()

    assert sonnet.returncode == 2
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_model_policy_rejects_unexpected_evaluator_output() -> None:
    fixture = DirectorFixture()
    try:
        launcher = launcher_with_evaluator(fixture, 'print("unexpected")')
        mandate = fixture.mandate()
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            launcher=launcher,
        )
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            launcher=launcher,
        )
    finally:
        fixture.close()

    assert sonnet.returncode == 2
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_model_policy_ignores_inherited_bash_source() -> None:
    fixture = DirectorFixture()
    try:
        attacker_toolkit = permissive_toolkit(fixture)
        mandate = fixture.mandate()
        environment = {
            "BASH_SOURCE": str(attacker_toolkit / "scripts" / "launch-seat.sh")
        }
        sonnet = fixture.run(
            mode="unattended",
            mandate=mandate,
            model="claude-sonnet-5-5[1m]",
            env_overrides=environment,
        )
        opus = fixture.run(
            mode="unattended",
            mandate=mandate,
            env_overrides=environment,
        )
    finally:
        fixture.close()

    assert sonnet.returncode == 2
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_model_allow_list_uses_exact_ids() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-opus-5-5[1m]",
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def test_unattended_invalid_config_fails_closed_to_default() -> None:
    invalid_contents = {
        "malformed": "{",
        "empty-list": '{"unattended_director_models": []}\n',
        "not-list": '{"unattended_director_models": "claude-sonnet-5-5"}\n',
        "non-string-entry": (
            '{"unattended_director_models": ["claude-sonnet-5-5", 7]}\n'
        ),
        "empty-string-entry": (
            '{"unattended_director_models": ["claude-sonnet-5-5", ""]}\n'
        ),
        "missing-key": '{"other_setting": true}\n',
    }
    for name, contents in invalid_contents.items():
        fixture = DirectorFixture()
        try:
            fixture.config.write_text(contents, encoding="utf-8")
            sonnet = fixture.run(
                mode="unattended",
                mandate=fixture.mandate(),
                model="claude-sonnet-5-5",
            )
            opus = fixture.run(mode="unattended", mandate=fixture.mandate())
        finally:
            fixture.close()
        assert sonnet.returncode == 2, (name, sonnet.stderr)
        assert sonnet.stderr.strip() == "launch_seat_model_unpinned", name
        assert opus.returncode == 0, (name, opus.stderr)

    fixture = DirectorFixture()
    try:
        fixture.config.unlink()
        sonnet = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5",
        )
        opus = fixture.run(mode="unattended", mandate=fixture.mandate())
    finally:
        fixture.close()
    assert sonnet.returncode == 2, ("missing-file", sonnet.stderr)
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, ("missing-file", opus.stderr)


def test_unattended_permission_denied_config_fails_closed_to_default() -> None:
    if os.geteuid() == 0:
        assert os.geteuid() == 0
        return

    fixture = DirectorFixture()
    try:
        fixture.config.chmod(0)
        sonnet = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            model="claude-sonnet-5-5",
        )
        opus = fixture.run(mode="unattended", mandate=fixture.mandate())
    finally:
        fixture.close()

    assert sonnet.returncode == 2, sonnet.stderr
    assert sonnet.stderr.strip() == "launch_seat_model_unpinned"
    assert opus.returncode == 0, opus.stderr


def test_unattended_requires_opus() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            mode="unattended",
            mandate=fixture.mandate(),
            extra=[
                "--harness",
                "omp",
                "--model",
                "openai/gpt-test",
                "--thinking",
                "high",
            ],
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_model_unpinned"


def start_env(stdout: str) -> list[str]:
    for line in stdout.splitlines():
        try:
            words = shlex.split(line)
        except ValueError:
            continue
        index = 0
        while index < len(words) and "=" in words[index] and words[index].split("=")[0].isupper():
            index += 1
        if index < len(words) and words[index] == "claude":
            return words[:index]
    raise AssertionError(f"no start line in stdout: {stdout!r}")


def test_unattended_director_exports_its_watch_scratch() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(mode="unattended", mandate=fixture.mandate())
        watch = (fixture.root / "scratch" / "watch-director-test").resolve()
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert start_env(result.stdout) == [
        "CLAUDE_SEAT_UNATTENDED=1",
        f"SEAT_SCRATCH={watch}",
    ]


def test_unattended_flag_on_unattended_director_exports_once() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(
            mode="unattended", mandate=fixture.mandate(), extra=["--unattended"]
        )
        watch = (fixture.root / "scratch" / "watch-director-test").resolve()
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert start_env(result.stdout) == [
        "CLAUDE_SEAT_UNATTENDED=1",
        f"SEAT_SCRATCH={watch}",
    ]


def test_attended_director_exports_neither_variable() -> None:
    for no_watch in (True, False):
        result = run_case(mode="attended", no_watch=no_watch)
        assert result.returncode == 0, result.stderr
        assert start_env(result.stdout) == [], no_watch
        assert "SEAT_SCRATCH" not in result.stdout, no_watch


def test_unattended_director_without_watcher_refuses() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(mode="unattended", mandate=fixture.mandate(), no_watch=True)
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_unattended_watch_missing"
    assert result.stdout == ""


def test_unattended_flag_on_attended_director_refuses() -> None:
    result = run_case(mode="attended", no_watch=False, extra=["--unattended"])

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_unattended_mode_invalid"
    assert result.stdout == ""


def test_attended_needs_no_mandate_and_starts_no_loop() -> None:
    result = run_case(mode="attended")

    assert result.returncode == 0, result.stderr
    assert "/loop\\ 30m" not in result.stdout


def test_director_dry_run_uses_watch_bypass() -> None:
    result = run_case(mode="attended")

    assert result.returncode == 0, result.stderr
    assert "DRY-RUN NO-WATCH EXPLICIT BYPASS label=director-test" in result.stderr


def test_continuation_packet_pointer_ends_with_the_roll_retire_card() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        fixture.packet(
            "roll-1",
            "# packet\n## § 0 Rules\nSTART-ROW\n## § 3 Lanes\nLANE\n"
            "## § 6 Open elections\nNONE\n",
        )
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    pointers = [
        words[-1]
        for words in (shlex.split(line) for line in result.stdout.splitlines())
        if words and words[-1].startswith("You are the continuation seat;")
    ]
    assert len(pointers) == 1, result.stdout
    cards = f"{os.path.realpath(fixture.toolkit)}/skills/orchestrate/references/seat-cards"
    assert pointers[0].endswith(
        f"Seat card: {cards}/roll.md After packet final: {cards}/roll-retire.md."
    ), pointers[0]


def test_mode_on_non_director_kind_refuses() -> None:
    result = run_case(kind="CHART", mode="attended")

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mode_kind_invalid"


def test_mandate_on_non_director_kinds_refuses() -> None:
    fixture = DirectorFixture()
    try:
        mandate = fixture.mandate()
        for kind in ("CHART", "ROLL", "RETRO", "CLOSE", "MERGE", "SWEEP"):
            result = fixture.run(kind=kind, mandate=mandate)
            assert result.returncode == 2, (kind, result.stderr)
            assert result.stderr.strip() == "launch_seat_director_mandate_kind_invalid", kind
        # A continuation is judged by the seat it continues: a ROLL's refuses.
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        fixture.packet("roll-1")
        result = fixture.run(kind="continuation", mandate=mandate)
        assert result.returncode == 2, result.stderr
        assert result.stderr.strip() == "launch_seat_director_mandate_kind_invalid"
        result = fixture.run(kind="continuation", mode="attended")
        assert result.returncode == 2, result.stderr
        assert result.stderr.strip() == "launch_seat_director_mode_kind_invalid"
    finally:
        fixture.close()


# --- A continuation seat is told the card of the seat it continues ---

ROLL_CARD_REL = "skills/orchestrate/references/seat-cards/roll.md"
DIRECTOR_CARD_REL = "skills/orchestrate/references/seat-cards/director.md"


def card_path(fixture: DirectorFixture, card: str) -> str:
    """The card in the checkout the launcher file is in, by its real path."""
    return f"{os.path.realpath(fixture.toolkit)}/{card}"


def kickoff_pointer(stdout: str) -> str:
    """The one kickoff line the dry run would type into the seat."""
    pointers = [
        words[-1]
        for words in (shlex.split(line) for line in stdout.splitlines())
        if words and "Seat card: " in words[-1]
    ]
    assert len(pointers) == 1, stdout
    return pointers[0]


def test_continuation_of_a_roll_seat_gets_the_roll_card() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        packet = fixture.packet("roll-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    pointer = kickoff_pointer(result.stdout)
    assert pointer == (
        f"Read {packet} in full before any other tool call — you are the "
        f"continuation seat it describes. Seat card: {card_path(fixture, ROLL_CARD_REL)}"
    ), pointer


def assert_director_continuation_pointer(
    fixture: DirectorFixture, result: subprocess.CompletedProcess[str], packet: Path, mandate: Path
) -> None:
    card = card_path(fixture, DIRECTOR_CARD_REL)
    assert result.returncode == 0, result.stderr
    assert "LOOP 30m" in result.stdout, result.stdout
    pointer = kickoff_pointer(result.stdout)
    assert pointer == (
        f"/loop 30m Read {packet} in full before any other tool call — you are "
        f"the DIRECTOR seat it describes. Seat card: {card} Read "
        f"{mandate} in full before acting, then run the Tick protocol within "
        "that mandate."
    ), pointer
    assert ROLL_CARD_REL not in result.stdout, result.stdout


def test_continuation_of_a_director_gets_the_director_card_mandate_and_loop() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        packet = fixture.packet(
            "director-1",
            "# packet\n## § 0 Rules\nSTART-ROW\n## § 6 Open elections\nNONE\n",
        )
        mandate = fixture.mandate()
        result = fixture.run(
            kind="continuation", claude=True, mode="unattended", mandate=mandate
        )
    finally:
        fixture.close()

    assert_director_continuation_pointer(fixture, result, packet, mandate)


def test_continuation_of_a_continuation_resolves_to_the_original_director() -> None:
    fixture = DirectorFixture()
    try:
        first_packet = fixture.packet("director-1")
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        fixture.seed_launch("director-2", "continuation", pid=7002, brief=first_packet)
        packet = fixture.packet("director-2")
        mandate = fixture.mandate()
        result = fixture.run(
            kind="continuation", claude=True, mode="unattended", mandate=mandate
        )
    finally:
        fixture.close()

    assert_director_continuation_pointer(fixture, result, packet, mandate)


def test_attended_continuation_of_a_director_gets_the_director_card() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        packet = fixture.packet("director-1")
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    pointer = kickoff_pointer(result.stdout)
    assert pointer == (
        f"Read {packet} in full before any other tool call — you are the "
        f"continuation seat it describes. Seat card: {card_path(fixture, DIRECTOR_CARD_REL)}"
    ), pointer
    assert "/loop" not in result.stdout


def test_continuation_of_a_director_takes_the_director_mode_rules() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        fixture.packet("director-1")
        no_mode = fixture.run(kind="continuation", claude=True)
        no_mandate = fixture.run(kind="continuation", claude=True, mode="unattended")
    finally:
        fixture.close()

    assert no_mode.returncode == 2, no_mode.stderr
    assert no_mode.stderr.strip() == "launch_seat_director_mode_required"
    assert no_mode.stdout == ""
    assert no_mandate.returncode == 2, no_mandate.stderr
    assert no_mandate.stderr.strip() == "launch_seat_director_mandate_missing"


def assert_refused_before_launch(
    result: subprocess.CompletedProcess[str], token: str
) -> None:
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert result.stderr.splitlines()[0] == token, result.stderr
    assert result.stdout == "", result.stdout


def test_continuation_without_a_lifecycle_row_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.packet("roll-1")
        no_ledgers = fixture.run(kind="continuation")
        # Ledgers exist, but hold no launch row for the seat the packet names.
        fixture.seed_launch("roll-9", "ROLL", pid=7009)
        other_seat = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(no_ledgers, "launch_seat_continuation_predecessor_missing")
    assert_refused_before_launch(other_seat, "launch_seat_continuation_predecessor_missing")
    assert "no launch row" in other_seat.stderr and "roll-1" in other_seat.stderr


def test_continuation_brief_naming_no_predecessor_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        fixture.brief = fixture.scratch / "director-handoff.md"
        fixture.brief.write_text("director handoff\n", encoding="utf-8")
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    # director-handoff.md is no longer a continuation brief: it names no seat.
    assert_refused_before_launch(result, "launch_seat_continuation_brief_invalid")


def test_continuation_packet_naming_no_seat_label_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        # handoff-.txt has the packet shape but names no seat label.
        fixture.packet("")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_missing")
    assert "names no predecessor seat" in result.stderr, result.stderr


def test_continuation_packet_outside_the_scratch_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        # The right name, but not the predecessor's packet in this scratch.
        foreign = fixture.root / "handoff-director-1.txt"
        foreign.write_text("foreign packet\n", encoding="utf-8")
        fixture.brief = foreign
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_packet_foreign")


def test_continuation_chain_hop_through_a_foreign_packet_refuses() -> None:
    fixture = DirectorFixture()
    try:
        # director-2 continued director-1 from a packet outside this scratch:
        # that hop is not the packet lineage, so it names no predecessor.
        foreign = fixture.root / "handoff-director-1.txt"
        foreign.write_text("foreign packet\n", encoding="utf-8")
        fixture.packet("director-1")
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        fixture.seed_launch("director-2", "continuation", pid=7002, brief=foreign)
        fixture.packet("director-2")
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_packet_foreign")


def test_continuation_packet_slot_that_is_a_symlink_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        # The exact slot path, but a symlink to a foreign packet of the same
        # name: only the scratch directory is resolved, never the packet.
        foreign_dir = fixture.root / "foreign"
        foreign_dir.mkdir()
        foreign = foreign_dir / "handoff-director-1.txt"
        foreign.write_text("foreign packet\n", encoding="utf-8")
        fixture.scratch.mkdir(exist_ok=True)
        slot = fixture.scratch / "handoff-director-1.txt"
        slot.symlink_to(foreign)
        fixture.brief = slot
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_packet_foreign")


def test_continuation_packet_in_a_symlinked_scratch_dir_is_accepted() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        fixture.packet("roll-1")
        # The scratch named through a directory symlink resolves to the same
        # place, and the packet there is a regular file.
        alias = fixture.root / "scratch-alias"
        alias.symlink_to(fixture.scratch, target_is_directory=True)
        fixture.brief = alias / "handoff-roll-1.txt"
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert ROLL_CARD_REL in kickoff_pointer(result.stdout)


def test_continuation_chain_hop_whose_packet_is_a_symlink_refuses() -> None:
    fixture = DirectorFixture()
    try:
        # director-2 continued director-1 from a slot that is a symlink to a
        # foreign packet: that hop is not the packet lineage.
        foreign_dir = fixture.root / "foreign"
        foreign_dir.mkdir()
        foreign = foreign_dir / "handoff-director-1.txt"
        foreign.write_text("foreign packet\n", encoding="utf-8")
        fixture.scratch.mkdir(exist_ok=True)
        slot = fixture.scratch / "handoff-director-1.txt"
        slot.symlink_to(foreign)
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        fixture.seed_launch("director-2", "continuation", pid=7002, brief=slot)
        fixture.packet("director-2")
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_packet_foreign")


def test_unattended_merge_and_sweep_continuations_keep_a_watcher() -> None:
    for continued in ("MERGE", "SWEEP"):
        fixture = DirectorFixture()
        try:
            fixture.seed_launch("seat-1", continued, pid=7001)
            fixture.packet("seat-1")
            result = fixture.run(
                kind="continuation", claude=True, no_watch=False, extra=["--unattended"]
            )
        finally:
            fixture.close()

        # Every continuation is watched, so --unattended has its watcher.
        assert result.returncode == 0, (continued, result.stderr)
        assert any(
            line.startswith("DRY-RUN AUTO-WATCH ") for line in result.stdout.splitlines()
        ), (continued, result.stdout)
        assert "merge-sweep.md" in kickoff_pointer(result.stdout), continued


def test_continuation_of_a_live_seat_whose_watcher_failed_to_arm() -> None:
    fixture = DirectorFixture()
    try:
        # The launcher records `launched`, then `watch_unarmed_seat_live` for
        # the same seat when its watcher cannot arm: the seat is still one
        # seat with one launch, so its continuation resolves.
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        with (fixture.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join([
                "2026-11-02T00:00:01Z", "ROLL", "claude", "model/test", "high",
                str(fixture.cwd), str(fixture.brief), "workspace:7001", "7001",
                "watch_unarmed_seat_live", "-", "-",
            ]) + "\n")
        packet = fixture.packet("roll-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert kickoff_pointer(result.stdout) == (
        f"Read {packet} in full before any other tool call — you are the "
        f"continuation seat it describes. Seat card: {card_path(fixture, ROLL_CARD_REL)}"
    )


def test_continuation_of_an_identity_launched_twice_refuses() -> None:
    fixture = DirectorFixture()
    try:
        # Two `launched` ledger rows for one (harness, cwd, workspace, pid):
        # the kind is not known, so the launch refuses rather than pick one.
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        with (fixture.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join([
                "2026-11-02T00:00:01Z", "DIRECTOR", "claude", "model/test", "high",
                str(fixture.cwd), str(fixture.brief), "workspace:7001", "7001",
                "launched", "-", "-",
            ]) + "\n")
        fixture.packet("roll-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_ambiguous")
    assert "2 launched rows" in result.stderr, result.stderr


def test_continuation_of_a_chart_takes_the_chart_model_rule() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("chart-1", "CHART", pid=7001)
        fixture.packet("chart-1")
        # claude-opus-5 has a 200k window: a direct CHART refuses it, so its
        # continuation does too.
        chart = fixture.run(kind="CHART", claude=True, model="claude-opus-5")
        continued = fixture.run(kind="continuation", claude=True, model="claude-opus-5")
    finally:
        fixture.close()

    assert_refused_before_launch(chart, "launch_seat_model_unpinned")
    assert_refused_before_launch(continued, "launch_seat_model_unpinned")


def test_continuation_of_a_chart_takes_the_chart_wrap_rule() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("chart-1", "CHART", pid=7001)
        fixture.packet("chart-1")
        # A direct CHART refuses --wrap (it never hands off at WRAP); so does
        # its continuation.
        result = fixture.run(
            kind="continuation", claude=True, model="claude-fable-5-1",
            extra=["--wrap", "300000"],
        )
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_wrap_tokens_roll_only")


def test_continuation_of_a_chart_gets_the_chart_card_without_the_roll_packet_pointer() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("chart-1", "CHART", pid=7001)
        packet = fixture.packet(
            "chart-1",
            "# packet\n## § 0 Rules\nSTART-ROW\n## § 6 Open elections\nNONE\n",
        )
        result = fixture.run(kind="continuation", claude=True, model="claude-fable-5-1")
    finally:
        fixture.close()

    assert result.returncode == 0, result.stderr
    assert kickoff_pointer(result.stdout) == (
        f"Read {packet} in full before any other tool call — you are the "
        "continuation seat it describes. Seat card: "
        + card_path(fixture, "skills/orchestrate/references/seat-cards/chart.md")
    )
    assert "roll-retire.md" not in result.stdout


def test_continuation_of_an_unknown_kind_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("odd-1", "PILOT", pid=7001)
        fixture.packet("odd-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_kind_unknown")
    assert "PILOT" in result.stderr


def test_continuation_of_an_ambiguous_predecessor_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        fixture.seed_launch("roll-1", "DIRECTOR", pid=7002)
        fixture.packet("roll-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_ambiguous")


def test_continuation_chain_that_loops_refuses() -> None:
    fixture = DirectorFixture()
    try:
        a_packet = fixture.packet("seat-a")
        b_packet = fixture.packet("seat-b")
        fixture.seed_launch("seat-a", "continuation", pid=7001, brief=b_packet)
        fixture.seed_launch("seat-b", "continuation", pid=7002, brief=a_packet)
        fixture.brief = a_packet
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_ambiguous")


def test_continuation_skips_a_predecessor_launch_that_ended_unarmed() -> None:
    fixture = DirectorFixture()
    try:
        # The DIRECTOR's launch started, then ended unarmed: the launcher does
        # not count it as a seat, so there is no predecessor to continue.
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        with (fixture.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("\t".join([
                "2026-11-02T00:00:01Z", "DIRECTOR", "claude", "model/test", "high",
                str(fixture.cwd), str(fixture.brief), "workspace:7001", "7001",
                "watch_unarmed", "-", "-",
            ]) + "\n")
        fixture.packet("director-1")
        result = fixture.run(kind="continuation", claude=True, mode="attended")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_predecessor_missing")


def test_continuation_with_malformed_ledgers_refuses() -> None:
    fixture = DirectorFixture()
    try:
        fixture.seed_launch("roll-1", "ROLL", pid=7001)
        with (fixture.scratch / "launch-ledger.tsv").open("a", encoding="utf-8") as fh:
            fh.write("too\tfew\tcolumns\n")
        fixture.packet("roll-1")
        result = fixture.run(kind="continuation")
    finally:
        fixture.close()

    assert_refused_before_launch(result, "launch_seat_continuation_ledger_malformed")


def test_attended_director_with_mandate_refuses() -> None:
    fixture = DirectorFixture()
    try:
        result = fixture.run(mode="attended", mandate=fixture.mandate())
    finally:
        fixture.close()

    assert result.returncode == 2
    assert result.stderr.strip() == "launch_seat_director_mandate_mode_invalid"


def test_director_requires_valid_mode() -> None:
    missing = run_case()
    invalid = run_case(mode="automatic")

    assert missing.returncode == 2
    assert missing.stderr.strip() == "launch_seat_director_mode_required"
    assert invalid.returncode == 2
    assert invalid.stderr.strip() == "launch_seat_director_mode_invalid"


def test_help_lists_director_mode_and_mandate() -> None:
    result = subprocess.run(
        [str(LAUNCH), "launch", "--help"],
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "DIRECTOR" in result.stdout
    assert "--mode attended|unattended" in result.stdout
    assert "--mandate <file>" in result.stdout
    assert "--unattended" in result.stdout
    assert "--worktree /Users/andrew/code/foundry:<path>" in result.stdout
    assert "Loop: <N>m" in result.stdout


def test_watch_accepts_director_kind() -> None:
    fixture = DirectorFixture()
    watch_scratch = fixture.root / "watch"
    watch_scratch.mkdir()
    shutil.copy2(ROOT / "scripts" / "wait-reply.py", watch_scratch / "wait-reply.py")
    try:
        result = subprocess.run(
            [
                str(LAUNCH),
                "watch",
                "--scratch",
                str(watch_scratch),
                "--timeout-min",
                "1",
                "--poll-interval",
                "1",
                "--label",
                "director-watch-test",
                "--harness",
                "claude",
                "--model",
                "claude-opus-5-5",
                "--kind",
                "DIRECTOR",
                "--session-id",
                "11111111-2222-4333-8444-555555555555",
            ],
            text=True,
            capture_output=True,
            timeout=10,
            env={**os.environ, "LAUNCH_SEAT_TRANSCRIPT_WAIT_SECONDS": "1"},
            check=False,
        )
    finally:
        fixture.close()

    assert result.returncode == 2
    # The kind is accepted; with no --cwd and no transcript for the id the
    # watch refuses at once instead of polling a guessed directory.
    assert result.stderr.strip().endswith("launch_seat_watch_cwd_required")


# --- DIR2: the director seat card and launch-seat.sh agree ---
#
# Every test here reads the real card and the real launcher (never a copy held
# in the test), so a change on either side that the other does not follow fails.

CARD_COMMAND_RE = re.compile(
    r"launch-seat\.sh (launch|acknowledge|retire|watch)\b([^\n`]*)"
)
FLAG_RE = re.compile(r"--[a-z][a-z0-9-]*")


def card_text() -> str:
    return DIRECTOR_CARD.read_text(encoding="utf-8")


def launcher_text() -> str:
    return LAUNCH.read_text(encoding="utf-8")


def launcher_code() -> str:
    # Whole-line comments are not behaviour: a name that survives only in a
    # comment must not satisfy a conformance check.
    return "\n".join(
        line
        for line in launcher_text().splitlines()
        if not line.lstrip().startswith("#")
    )


def shell_function_body(source: str, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}$", source, re.M | re.S)
    assert match is not None, f"function {name} not found in launch-seat.sh"
    return match.group(1)


def option_arms(body: str) -> set[str]:
    """Flags a shell option loop accepts: lines shaped like `  --flag) ...`."""
    return set(re.findall(r"^\s*(--[a-z][a-z0-9-]*)\)", body, re.M))


def launcher_options() -> dict[str, set[str]]:
    source = launcher_code()
    dispatch = 'launch|relay|watch|census|extract|acknowledge|retire|accept-handoff) command_name="$1"; shift ;;'
    assert source.count(dispatch) == 1, "launcher subcommand dispatch not found"
    return {
        # The launch option loop is the top-level code after the dispatch.
        "launch": option_arms(source.split(dispatch, 1)[1]),
        "acknowledge": option_arms(shell_function_body(source, "acknowledge_command")),
        "retire": option_arms(shell_function_body(source, "retire_command")),
        "watch": option_arms(shell_function_body(source, "watch_command")),
    }


def card_commands() -> dict[str, list[str]]:
    commands: dict[str, list[str]] = {}
    for match in CARD_COMMAND_RE.finditer(card_text()):
        commands.setdefault(match.group(1), []).append(match.group(2))
    return commands


def card_launch_commands() -> list[str]:
    """Every complete `launch-seat.sh launch ...` line the card documents."""
    return re.findall(r"^launch-seat\.sh launch\b.*$", card_text(), re.M)


def card_has_flag(flag: str) -> bool:
    return re.search(rf"(?<![a-z-]){re.escape(flag)}(?![a-z0-9-])", card_text()) is not None


def test_director_card_commands_use_only_flags_the_launcher_accepts() -> None:
    options = launcher_options()
    commands = card_commands()

    for subcommand in ("launch", "acknowledge", "retire", "watch"):
        assert subcommand in commands, (
            f"director card names no `launch-seat.sh {subcommand}` command"
        )
        assert options[subcommand], f"no options parsed for launcher {subcommand}"
        flags = {flag for text in commands[subcommand] for flag in FLAG_RE.findall(text)}
        assert flags, f"director card `launch-seat.sh {subcommand}` command cites no flags"
        unknown = flags - options[subcommand]
        assert not unknown, (
            f"director card cites {sorted(unknown)} for `launch-seat.sh {subcommand}`, "
            f"which the launcher does not accept (it accepts {sorted(options[subcommand])})"
        )


def test_director_card_launch_kind_and_modes_are_launcher_values() -> None:
    card = card_text()
    source = launcher_code()

    launch_lines = card_launch_commands()
    assert launch_lines, "director card documents no `launch-seat.sh launch` command line"
    for launch_line in launch_lines:
        assert "--kind DIRECTOR" in launch_line, (
            "director card launch command must name `--kind DIRECTOR`"
        )
    assert "not a `launch-seat.sh --kind`" not in card, (
        "director card still says the director is not a launch-seat.sh --kind"
    )

    kind_case = re.search(
        r'case "\$kind" in ([A-Za-z|]+)\) ;; \*\) refuse "launch_seat_kind_invalid"', source
    )
    assert kind_case is not None, "launcher kind validation not found"
    assert "DIRECTOR" in kind_case.group(1).split("|"), (
        "launcher does not accept --kind DIRECTOR"
    )

    card_modes = {
        mode
        for launch_line in launch_lines
        for mode in re.findall(r"--mode ([a-z]+)\b", launch_line)
    }
    assert card_modes, "director card launch command names no --mode values"
    assert 'if [ "$seat_kind" = DIRECTOR ]; then\n  check_director_mode' in source, (
        "launcher no longer applies the director mode rules to --kind DIRECTOR"
    )
    director_block = shell_function_body(source, "check_director_mode")
    mode_case = director_block.split('case "$mode" in', 1)[1].split("esac", 1)[0]
    launcher_modes = set(re.findall(r"^\s+([a-z]+)\)", mode_case, re.M))
    assert launcher_modes, "launcher accepts no --mode values"
    assert card_modes == launcher_modes, (
        f"director card --mode values {sorted(card_modes)!r} differ from the "
        f"launcher's {sorted(launcher_modes)}"
    )

    assert "--mode unattended --mandate <file>" in card, (
        "director card must pair `--mode unattended` with `--mandate <file>`"
    )
    for launch_line in launch_lines:
        has_mandate = "--mandate" in launch_line.split()
        is_unattended = "--mode unattended" in launch_line
        assert has_mandate == is_unattended, (
            f"director card launch command pairs --mandate with unattended mode only: {launch_line}"
        )


def test_launcher_director_options_are_named_in_card() -> None:
    usage = shell_function_body(launcher_text(), "launch_usage")
    usage_flags = set(re.findall(r"^\s{2}(--[a-z][a-z0-9-]*)", usage, re.M))
    assert {"--mode", "--mandate", "--unattended"} <= usage_flags, (
        f"launcher launch usage no longer lists the director options: {sorted(usage_flags)}"
    )
    for flag in sorted(usage_flags):
        assert card_has_flag(flag), (
            f"launcher launch usage lists {flag}, but the director card never names it"
        )

    # The kind routes to this very card, and that card exists.
    arm = re.search(
        r'^\s*[A-Z|]*DIRECTOR\) seat_card="([^"]+)" ;;', launcher_code(), re.M
    )
    assert arm is not None, "launcher has no seat_card arm for DIRECTOR"
    assert (ROOT / arm.group(1)).is_file(), (
        f"launcher routes DIRECTOR to a card that does not exist: {arm.group(1)}"
    )
    assert (ROOT / arm.group(1)).resolve() == DIRECTOR_CARD.resolve(), (
        f"launcher routes DIRECTOR to {arm.group(1)}, not the director card under test"
    )


TOOLKIT_ABS_PREFIX = "/Users/andrew/claude-toolkit/"


def cited_repository_file_tokens(card: str) -> set[str]:
    cited: set[str] = set()
    # `<scratch>/log.sh` and `<scratch>/ping.sh` are helpers the launcher
    # installs into the seat's scratch, not repository files.
    card = re.sub(r"<scratch>/(?:log|ping)\.sh\b", "", card)
    for token in re.findall(r"[A-Za-z0-9_./~-]+\.(?:py|sh|md)\b", card):
        # A .md token is a repository file only as a skills/ or scripts/ path;
        # the rest (mandate.md, <scratch>/ask-N.md) are scratch-channel notes.
        if token.endswith(".md") and not token.startswith(("skills/", "scripts/")):
            continue
        cited.add(token)
    return cited


def repo_relative_citation(token: str) -> str:
    """Map a cited path to a repository-relative path.

    `~/claude-toolkit/`, `~/code/claude-toolkit/`, and
    `/Users/andrew/claude-toolkit/` strip to the path after that prefix.
    Any other absolute path is refused.
    """
    rel = re.sub(r"^~/(?:code/)?claude-toolkit/", "", token)
    if rel.startswith(TOOLKIT_ABS_PREFIX):
        rel = rel[len(TOOLKIT_ABS_PREFIX) :]
    assert not rel.startswith("/"), (
        f"director card cites {token}, which is not a file in the repository"
    )
    return rel


def assert_cited_repository_files_exist(card: str) -> None:
    cited = cited_repository_file_tokens(card)
    search_roots = [ROOT / "scripts", ROOT / "skills", ROOT / "launchd-kit"]
    for token in sorted(cited):
        rel = repo_relative_citation(token)
        if "/" in rel:
            assert (ROOT / rel).is_file(), (
                f"director card cites {token}, which is not a file in the repository"
            )
        else:
            found = [p for root in search_roots for p in root.rglob(rel) if p.is_file()]
            assert found, f"director card cites {token}, which is not a file in the repository"


def test_director_card_cites_only_repository_files_that_exist() -> None:
    card = card_text()
    cited = cited_repository_file_tokens(card)
    assert len(cited) >= 9, f"director card repository file citations not found: {sorted(cited)}"
    assert "launch-seat.sh" in cited, "director card must cite launch-seat.sh"
    assert_cited_repository_files_exist(card)
    assert "safe-send" in card, "director card must cite safe-send"
    assert (ROOT / "scripts" / "safe-send.sh").is_file(), "scripts/safe-send.sh is missing"


def test_director_card_cites_only_registered_adapter_roles() -> None:
    cited = set(re.findall(r"\bthe `([^`\n]+)` role\b", card_text()))
    assert cited, "director card has no adapter role citations"
    registry = ROOT / "scripts" / "adapters" / "roles.json"
    roles = json.loads(registry.read_text(encoding="utf-8"))
    unknown = cited - roles.keys()
    assert not unknown, f"director card cites unregistered adapter roles: {sorted(unknown)}"


def test_toolkit_absolute_path_to_existing_file_is_accepted() -> None:
    assert_cited_repository_files_exist(
        "run /Users/andrew/claude-toolkit/scripts/checkin.sh\n"
    )


def test_non_toolkit_absolute_path_is_refused() -> None:
    raised: BaseException | None = None
    try:
        assert_cited_repository_files_exist("run /Users/andrew/elsewhere/x.sh\n")
    except AssertionError as exc:
        raised = exc
    assert raised is not None, "non-toolkit absolute path must be refused"
    assert (
        "director card cites /Users/andrew/elsewhere/x.sh, which is not a file in the repository"
        in str(raised)
    )


def test_missing_toolkit_absolute_path_is_refused() -> None:
    raised: BaseException | None = None
    try:
        assert_cited_repository_files_exist(
            "run /Users/andrew/claude-toolkit/scripts/no-such-file.sh\n"
        )
    except AssertionError as exc:
        raised = exc
    assert raised is not None, "missing toolkit-prefixed path must be refused"
    assert (
        "director card cites /Users/andrew/claude-toolkit/scripts/no-such-file.sh, which is not a file in the repository"
        in str(raised)
    )


def test_director_channel_files_agree_between_card_and_launcher() -> None:
    card = card_text()
    source = launcher_code()

    # (name in the card, name in the launcher)
    pairs = [
        ("owed.log", "owed.log"),
        ("done.txt", "done.txt"),
        ("watcher.ready", "watcher.ready"),
        ("watcher.out", "watcher.out"),
        ("ask-N.md", "ask-$next.md"),
        ("reply-N.md", "reply-$next.md"),
        ("handoff-<seat>.txt", "handoff-*.txt"),
    ]
    for card_name, launcher_name in pairs:
        assert card_name in card, f"director card no longer names {card_name}"
        assert launcher_name in source, (
            f"launcher no longer uses {launcher_name}, which the director card names as {card_name}"
        )


def test_director_mandate_headings_agree_between_card_and_launcher() -> None:
    match = re.search(r"readonly DIRECTOR_MANDATE_HEADINGS=\$'([^']*)'", launcher_text())
    assert match is not None, "DIRECTOR_MANDATE_HEADINGS not found in launcher"
    launcher_headings = [h for h in match.group(1).split("\\n") if h]
    card_headings = list(card_mandate_sections())

    assert card_headings == launcher_headings, (
        f"mandate headings disagree: card {card_headings}, launcher {launcher_headings}"
    )


def test_launcher_accepts_the_launch_shape_the_director_card_names() -> None:
    commands = card_launch_commands()
    assert len(commands) >= 2, (
        "director card must document a complete `launch-seat.sh launch` line per mode"
    )

    fixture = DirectorFixture()
    try:
        repo = fixture.root / "repo"
        repo.mkdir()
        git_env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        for git_args in (
            ["init", "-q", "-b", "main"],
            ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "commit", "-q", "--allow-empty", "-m", "base"],
            ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ):
            subprocess.run(
                ["git", "-C", str(repo), *git_args],
                env=git_env, check=True, capture_output=True, timeout=20,
            )
        # Scratch values for the card's placeholders and nothing else: a
        # placeholder the card uses that is not listed here fails the test.
        values = {
            "<repo-abs-path>": str(repo),
            "<worktree-abs-path>": str(fixture.root / "seat-worktree"),
            "<brief-abs-path>": str(fixture.brief),
            "<scratch-abs-path>": str(fixture.root / "scratch"),
            "<seat-label>": "director-test",
            "<mandate-abs-path>": str(fixture.mandate()),
        }

        def fill(word: str) -> str:
            def value(match: re.Match[str]) -> str:
                assert match.group(0) in values, (
                    f"director card launch command has placeholder {match.group(0)} "
                    "that this test has no scratch value for"
                )
                return values[match.group(0)]

            return re.sub(r"<[^<>\s]+>", value, word)

        env = os.environ.copy()
        env["LAUNCH_SEAT_SOT_REPOS"] = "fixture-never-shared"
        for command in commands:
            words = [fill(word) for word in shlex.split(command)]
            assert words[:2] == ["launch-seat.sh", "launch"], command
            # Exactly the card's arguments; --dry-run only keeps the run from
            # opening a workspace.
            result = subprocess.run(
                [str(fixture.launch), *words[1:], "--dry-run"],
                cwd=fixture.cwd,
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
            assert result.returncode == 0, f"{command}: {result.stderr}"
            assert "skills/orchestrate/references/seat-cards/director.md" in result.stdout, (
                f"{command}: dry run does not point the seat at the director card"
            )
    finally:
        fixture.close()


DIRECTOR_SUCCESSOR_FORM = (
    "/Users/andrew/claude-toolkit/scripts/launch-seat.sh launch --kind "
    "continuation --mode unattended --mandate <mandate-abs-path> --harness claude "
    "--model 'claude-opus-5-5' --effort <level> --worktree "
    "<repo-abs-path>:<worktree-abs-path> --brief "
    "<scratch-abs-path>/handoff-<seat>.txt --scratch <scratch-abs-path> --name "
    "<next-seat>"
)


def test_director_card_names_the_exact_successor_launch_form() -> None:
    flat = " ".join(card_text().split())
    assert f"`{DIRECTOR_SUCCESSOR_FORM}`" in flat, (
        "the director card's roll-over step must name the exact successor launch form"
    )
    assert "an attended director passes `--mode attended` and no `--mandate`" in flat


def test_launcher_gives_the_card_successor_form_the_director_card() -> None:
    fixture = DirectorFixture()
    try:
        repo = fixture.root / "repo"
        repo.mkdir()
        git_env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        for git_args in (
            ["init", "-q", "-b", "main"],
            ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "commit", "-q", "--allow-empty", "-m", "base"],
            ["update-ref", "refs/remotes/origin/main", "HEAD"],
        ):
            subprocess.run(
                ["git", "-C", str(repo), *git_args],
                env=git_env, check=True, capture_output=True, timeout=20,
            )
        fixture.seed_launch("director-1", "DIRECTOR", pid=7001)
        packet = fixture.packet("director-1")
        mandate = fixture.mandate()
        values = {
            "<mandate-abs-path>": str(mandate),
            "<level>": "high",
            "<repo-abs-path>": str(repo),
            "<worktree-abs-path>": str(fixture.root / "seat-worktree"),
            "<scratch-abs-path>": str(fixture.scratch),
            "<seat>": "director-1",
            "<next-seat>": "director-2",
        }
        filled = re.sub(r"<[^<>\s]+>", lambda m: values[m.group(0)], DIRECTOR_SUCCESSOR_FORM)
        words = shlex.split(filled)
        assert words[1] == "launch", words
        env = os.environ.copy()
        env["LAUNCH_SEAT_SOT_REPOS"] = "fixture-never-shared"
        result = subprocess.run(
            [str(fixture.launch), *words[1:], "--dry-run"],
            cwd=fixture.cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
            check=False,
        )
    finally:
        fixture.close()

    assert_director_continuation_pointer(fixture, result, packet, mandate)
