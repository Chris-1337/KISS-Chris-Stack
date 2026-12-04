"""Repository content checks only. Copilot discovery requires a real host run."""

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).parents[1]
CANONICAL_SKILL = "skills/kiss-chris-stack/SKILL.md"
REPOSITORY_INSTRUCTIONS = ".github/copilot-instructions.md"
SKILL_ENTRYPOINT = ".github/skills/kiss-chris-stack/SKILL.md"
SUPPORT_GUIDE = "docs/GITHUB-COPILOT.md"


def read(relative):
    path = ROOT / relative
    assert path.is_file(), f"Missing Copilot repository contract file: {relative}"
    return path.read_text(encoding="utf-8")


def test_repository_instructions_point_to_the_existing_stack():
    instructions = read(REPOSITORY_INSTRUCTIONS)
    assert "AGENTS.md" in instructions
    assert CANONICAL_SKILL in instructions or SKILL_ENTRYPOINT in instructions


def test_copilot_skill_entrypoint_points_to_shared_workflow_and_project_rules():
    skill = read(SKILL_ENTRYPOINT)
    frontmatter = re.match(r"\A---\s*\n(.*?)\n---\s*\n", skill, re.DOTALL)
    assert frontmatter, "Copilot skill requires YAML frontmatter"
    assert re.search(r"(?m)^name:\s*['\"]?kiss-chris-stack(?:['\"])?\s*$", frontmatter[1])
    assert re.search(r"(?m)^description:[ \t]*\S", frontmatter[1])
    assert re.search(r"(?<![\w/])(?:\.\./)*" + re.escape(CANONICAL_SKILL), skill[frontmatter.end():])
    assert "AGENTS.md" in skill[frontmatter.end():]


def test_support_guide_describes_each_copilot_surface_and_its_evidence():
    guide = read(SUPPORT_GUIDE).lower()
    surfaces = (r"\b(vs code|visual studio code|ide)\b", r"\bcli\b", r"cloud (?:coding )?agent|coding agent", r"code review")
    for surface in surfaces:
        assert re.search(surface, guide), f"Missing Copilot surface: {surface}"
    assert "https://docs.github.com/" in guide or "https://code.visualstudio.com/" in guide
    assert re.search(r"document(?:ed|ation)", guide)
    assert re.search(r"unverified|unmeasured|not (?:yet )?(?:verified|tested|observed|measured|run)", guide)
    assert re.search(r"discov(?:er|ery)|load(?:ed|ing)|runtime|live host|host behavior", guide)


def test_copilot_guidance_does_not_promise_codex_native_parity():
    guide = read(SUPPORT_GUIDE).lower()
    limits = r"unsupported|unavailable|unverified|codex[- ](?:native|specific|only)|host[- ]specific|depends|varies|\b(?:no|not|cannot)\b"
    paragraphs = re.split(r"\n\s*\n", guide)
    for feature in (r"\bmcp\b", r"native goals?", r"plugin.*(?:lifecycle|hooks?)|marketplace"):
        assert any(re.search(feature, paragraph) and re.search(limits, paragraph) for paragraph in paragraphs), (
            f"Missing host capability limit: {feature}"
        )

    for relative in (REPOSITORY_INSTRUCTIONS, SKILL_ENTRYPOINT, SUPPORT_GUIDE):
        guidance = read(relative).lower()
        forbidden = (
            r"(?:provides?|offers?|achieves?|guarantees?|has)\s+(?:the\s+)?(?:full|complete)\s+(?:codex[- ]native\s+|codex\s+)?parity",
            r"(?:mcp|native goals?|plugin lifecycle)[^.\n]{0,40}\b(?:is|are)\s+(?:universally available|(?:supported|available) (?:on|in|across) (?:all|every) (?:copilot )?(?:hosts?|surfaces?))",
        )
        for claim in forbidden:
            assert not re.search(claim, guidance), f"Unsupported parity claim in {relative}: {claim}"


@pytest.mark.parametrize(("role", "expected_work"), [
    ("test", r"\bred\b|expected failure|fail(?:ing|ure)"),
    ("implementation", r"\bgreen\b|tests pass|passing tests|make .* pass"),
    ("evaluation", r"independent|acceptance criteria|verify|evidence"),
])
def test_copilot_custom_agents_have_separate_stack_role_profiles(role, expected_work):
    matches = []
    for path in (ROOT / ".github/agents").glob("*.agent.md"):
        profile = path.read_text(encoding="utf-8").lower()
        frontmatter = re.match(r"\A---\s*\n(.*?)\n---\s*\n", profile, re.DOTALL)
        if frontmatter:
            name = re.search(rf"(?m)^name:[ \t]*[^\n]*\b{role}\b[^\n]*$", frontmatter[1])
            if name:
                matches.append((path, profile, frontmatter[1], name[0]))

    assert len(matches) == 1, f"Expected one Copilot {role} agent profile under .github/agents, found {len(matches)}"
    path, profile, frontmatter, name = matches[0]
    assert set(re.findall(r"\b(?:test|implementation|evaluation)\b", name)) == {role}, (
        f"Each stack role requires a separate Copilot profile: {path.name}"
    )
    assert re.search(r"(?m)^description:[ \t]*\S", frontmatter), f"Missing profile description: {path.name}"
    assert re.search(expected_work, profile), f"Missing {role} role boundary: {path.name}"
    claimed_discovery = (
        r"(?:copilot|(?:this|the) (?:agent|profile)) (?:has been |is |was )?(?:automatically )?"
        r"(?:discovers?|discovered|loaded)[^.\n]*(?:all|every) (?:copilot )?(?:hosts?|surfaces?)"
        r"|(?:this|the) (?:agent|profile) (?:has been|is|was) (?:verified|confirmed|observed) "
        r"(?:to be )?(?:discovered|loaded)"
    )
    assert not re.search(claimed_discovery, profile), f"Unsupported host discovery claim: {path.name}"
