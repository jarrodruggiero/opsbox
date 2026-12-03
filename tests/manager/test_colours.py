"""The page's colours: what people read stays readable, and the copies of the accent agree.

The stylesheet holds the colours, but the mark and the terminal can't read its
variables, so they carry their own copies, which a change of scheme can miss.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from opsbox.manager.supervisor import STATE_LABELS

STATIC = Path(__file__).resolve().parents[2] / "rootfs/usr/local/lib/opsbox/manager/static"
CSS = (STATIC / "manager.css").read_text()
LIGHT_PART, DARK_PART = CSS.split("@media (prefers-color-scheme: dark)", 1)
TOKEN = re.compile(r"--([a-z-]+):\s*([^;]+);")

LIGHT = dict(TOKEN.findall(LIGHT_PART))
DARK = {**LIGHT, **dict(TOKEN.findall(DARK_PART.split("\n}\n", 1)[0]))}


def rules(selector_part: str) -> list[str]:
    """The declarations of every rule whose selector names this class, outside media blocks too."""
    return [body for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
            if re.search(rf"{re.escape(selector_part)}(?![\w-])", selectors)]


def luminance(colour: str) -> float:
    """WCAG relative luminance of #rgb, #rrggbb or rgb(r g b)."""
    if colour.startswith("rgb("):
        channels = [int(part) / 255 for part in colour[4:-1].replace(",", " ").split()]
    else:
        digits = colour.lstrip("#")
        if len(digits) == 3:
            digits = "".join(c * 2 for c in digits)
        channels = [int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """WCAG contrast ratio of two colours."""
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
@pytest.mark.parametrize("ink", ["text", "muted", "accent", "down"])
@pytest.mark.parametrize("ground", ["bg", "panel-solid", "sunken"])
def test_words_on_the_page_are_readable(theme: dict[str, str], ink: str, ground: str) -> None:
    """Down is here for the words on a danger button."""
    assert contrast(theme[ink], theme[ground]) >= 4.5


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
@pytest.mark.parametrize("ground", ["bg", "panel-solid", "sunken"])
def test_a_notices_edge_and_a_refusal_stand_out(theme: dict[str, str], ground: str) -> None:
    """Up is a notice's edge, a graphic, at 3:1. Warn is the words of a refused row, so 4.5:1."""
    assert contrast(theme["up"], theme[ground]) >= 3
    assert contrast(theme["warn"], theme[ground]) >= 4.5


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
@pytest.mark.parametrize("mark", ["act-ready", "act-working", "act-waiting", "act-shell", "act-error"])
@pytest.mark.parametrize("ground", ["bg", "panel-solid", "sunken"])
def test_the_marks_are_readable(theme: dict[str, str], mark: str, ground: str) -> None:
    """A tab's mark or a badge's symbol is all an unselected tab has to say: held to the words' 4.5:1."""
    assert contrast(theme[mark], theme[ground]) >= 4.5


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
def test_the_main_button_is_readable_across_its_gradient(theme: dict[str, str]) -> None:
    stops = re.findall(r"#[0-9a-f]{3,6}", theme["accent-grad"])
    assert len(stops) >= 2
    for stop in stops:
        assert contrast(theme["on-accent"], stop) >= 4.5


def test_the_mark_uses_the_accent_in_both_themes() -> None:
    """The favicon can't read the stylesheet's variables."""
    icon = (STATIC / "icon.svg").read_text()
    light, dark = icon.split("@media (prefers-color-scheme: dark)", 1)
    assert f".top {{ stroke: {LIGHT['accent']}; }}" in light
    assert f".top {{ stroke: {DARK['accent']}; }}" in dark


def test_the_terminal_uses_the_page_s_colours() -> None:
    """xterm takes its theme as values, not variables, and the terminal stays dark in both themes."""
    script = (STATIC / "manager.js").read_text()
    assert f'cursor: "{DARK["accent"]}"' in script
    backgrounds = set(re.findall(r'background: "(#[0-9a-f]{6})"', script))
    assert len(backgrounds) == 1
    ground = backgrounds.pop()
    assert f"background: {ground};" in CSS
    assert f"background-color: {ground};" in CSS


@pytest.mark.parametrize("state", sorted(STATE_LABELS))
def test_each_remote_control_state_has_a_colour_on_its_tab(state: str) -> None:
    """A provider's tab colours its mark by the state, as a conversation's tab does."""
    assert any("color:" in body for body in rules(f".remote-{state}")), state


def test_whatever_turns_stops_for_reduced_motion() -> None:
    """Every mark that keeps turning is listed where reduced motion turns animation off."""
    reduced = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
    reduced = reduced[:reduced.index("}") + 1]
    animated = [selectors.strip() for selectors, body in re.findall(r"([^{}@]+)\{([^{}]*)\}", CSS)
                if "animation:" in body and "infinite" in body]
    assert animated, "no animated rule found: the test would pass whatever the stylesheet said"
    for selectors in animated:
        for selector in selectors.split(","):
            assert selector.strip() in reduced, selector


def colour_of(selector: str) -> str:
    """The colour the stylesheet gives this selector, which has to be one."""
    colours = {value.strip() for body in rules(selector) for value in re.findall(r"(?<![-\w])color:([^;]+);", body)}
    assert len(colours) == 1, (selector, colours)
    return colours.pop()


@pytest.mark.parametrize("state", sorted(STATE_LABELS))
def test_a_states_badge_and_tab_mark_agree(state: str) -> None:
    """The top bar's badge and a provider's tab show one state in one colour."""
    assert colour_of(f".state-{state} .symbol") == colour_of(f".remote-{state}")
