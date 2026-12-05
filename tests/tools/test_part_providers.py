# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Part providers: many sources, none privileged.

The requirement is that no provider is a default and all are searched
equally. That is easy to state and easy to erode: a fallback order, a
relevance sort, or a "primary" setting each quietly turns one source
into the answer for every query and hands its operator the tool surface.

So these tests assert the neutrality directly rather than trusting the
docstrings: every enabled provider is queried, the merged order is
alphabetical rather than ranked, one source cannot crowd out another,
and a provider that cannot answer says why instead of returning an
empty list that would read as "no such part".

Network is stubbed throughout (the session-wide guard in conftest
blocks urllib anyway), so none of this depends on a third party being
reachable.
"""

from __future__ import annotations

import pytest

from eda_agent.libimport.providers import (
    PartHit,
    ProviderError,
    ProviderUnavailable,
    available_providers,
    get_provider,
    search_all,
)
from tests.support import fake_mcp_into


class _Fake:
    """A provider whose behaviour each test dictates."""

    def __init__(self, name, hits=(), raises=None, description="fake"):
        self.name = name
        self.description = description
        self._hits = list(hits)
        self._raises = raises
        self.searched = 0

    def search(self, query, limit=20):
        self.searched += 1
        if self._raises is not None:
            raise self._raises
        return [PartHit(provider=self.name, part_id=h, mpn=h) for h in self._hits][:limit]

    def fetch(self, part_id):
        return {"provider": self.name, "part_id": part_id}


@pytest.fixture(autouse=True)
def _configured_registry(monkeypatch):
    """Point the registry client somewhere for tests that exercise it.

    The provider ships with NO default URL on purpose: a default would
    aim every install at one company's service. So these tests have to
    configure it, exactly as a real user must. The URL is a stub host
    and the HTTP layer is faked, so nothing leaves the machine.
    """
    monkeypatch.setenv("PARTS_REGISTRY_URL", "https://registry.invalid")


@pytest.fixture
def only_fakes(monkeypatch):
    """Replace the real registry so tests never touch a network."""

    def install(*providers):
        monkeypatch.setattr(
            "eda_agent.libimport.providers.available_providers",
            lambda: sorted(providers, key=lambda p: p.name),
        )
        return providers

    return install


# ---------------------- neutrality ----------------------------------


def test_every_provider_is_queried(only_fakes):
    """Not "first one that answers": all of them, every time."""
    a, b, c = only_fakes(_Fake("aaa", ["1"]), _Fake("mmm", ["2"]), _Fake("zzz", ["3"]))
    result = search_all("x")
    assert (a.searched, b.searched, c.searched) == (1, 1, 1)
    assert result["count"] == 3


def test_a_rich_provider_cannot_crowd_out_the_others(only_fakes):
    """The cap is per provider, so one big registry cannot dominate."""
    only_fakes(_Fake("aaa", [str(i) for i in range(100)]), _Fake("zzz", ["only-one"]))
    result = search_all("x", limit_per_provider=5)
    by_provider = {}
    for hit in result["hits"]:
        by_provider.setdefault(hit["provider"], []).append(hit)
    assert len(by_provider["aaa"]) == 5
    assert len(by_provider["zzz"]) == 1


def test_merged_order_is_alphabetical_not_ranked(only_fakes):
    """Ordering must carry no quality judgement.

    Sorting by anything else (hit count, response time, a preference
    list) would make one source systematically appear first, which is
    the same thing as having a default.
    """
    only_fakes(_Fake("zzz", ["z1"]), _Fake("aaa", ["a1"]))
    hits = search_all("x")["hits"]
    assert [h["provider"] for h in hits] == ["aaa", "zzz"]


# ---------------------- failure honesty ------------------------------


def test_unavailable_provider_does_not_suppress_the_others(only_fakes):
    dead = _Fake("dead", raises=ProviderUnavailable("endpoint withdrawn"))
    live = _Fake("live", ["ok1", "ok2"])
    only_fakes(dead, live)
    result = search_all("x")
    assert result["count"] == 2
    assert result["providers"]["dead"]["ok"] is False
    assert "withdrawn" in result["providers"]["dead"]["unavailable"]
    assert result["providers"]["live"]["ok"] is True


def test_unavailable_is_not_reported_as_no_results(only_fakes):
    """The distinction the whole fan-out depends on.

    An empty list from a dead endpoint would read as "this source has no
    such part", which it is in no position to claim.
    """
    only_fakes(_Fake("dead", raises=ProviderUnavailable("gone")))
    result = search_all("x")
    assert result["count"] == 0
    assert result["providers"]["dead"]["ok"] is False
    assert "unavailable" in result["providers"]["dead"]


def test_an_unexpected_exception_in_one_provider_is_contained(only_fakes):
    """A buggy provider must not take the search down with it."""
    only_fakes(_Fake("boom", raises=RuntimeError("kaboom")), _Fake("fine", ["a"]))
    result = search_all("x")
    assert result["count"] == 1
    assert "kaboom" in result["providers"]["boom"]["error"]


def test_no_reachable_provider_is_stated_explicitly():
    """ "Nothing found" and "nothing could answer" must not look alike."""
    import asyncio

    from eda_agent.tools.parts import register_parts_tools

    captured = {}

    _Capture = fake_mcp_into(captured)

    register_parts_tools(_Capture())

    import eda_agent.libimport.providers as prov

    original = prov.available_providers
    prov.available_providers = lambda: [_Fake("dead", raises=ProviderUnavailable("gone"))]
    try:
        out = asyncio.run(captured["part_search"](query="anything"))
    finally:
        prov.available_providers = original
    assert out["count"] == 0
    assert "NO provider could answer" in out["note"]


# ---------------------- real providers -------------------------------


def test_easyeda_search_refuses_rather_than_returning_empty():
    """Verified against the live service: the endpoint is withdrawn."""
    from eda_agent.libimport.providers.easyeda import EasyEdaProvider

    with pytest.raises(ProviderUnavailable) as excinfo:
        EasyEdaProvider().search("anything")
    assert "search" in str(excinfo.value).lower()


# ---------------------- selection, not ranking -----------------------


def test_unknown_provider_names_the_enabled_ones():
    with pytest.raises(ProviderError) as excinfo:
        get_provider("no-such-registry")
    assert "enabled:" in str(excinfo.value)


def test_correlation_groups_across_providers(only_fakes):
    """Answers "who has this part", the question a fan-out raises."""
    a, b = _Fake("aaa"), _Fake("zzz")
    a.search = lambda q, limit=20: [PartHit(provider="aaa", part_id="a1", mpn="LM358")]
    b.search = lambda q, limit=20: [PartHit(provider="zzz", part_id="z1", mpn="lm-358")]
    only_fakes(a, b)

    groups = search_all("lm358")["by_mpn"]
    assert len(groups) == 1, "cosmetic spelling differences must fold"
    assert groups[0]["provider_count"] == 2
    # Providers listed alphabetically inside the group, for the same
    # reason the hit list is: any other order reads as a recommendation.
    assert [p["provider"] for p in groups[0]["providers"]] == ["aaa", "zzz"]


def test_correlation_does_not_fold_wildcard_part_numbers(only_fakes):
    """``...C8Tx`` is a FAMILY placeholder, not a spelling of ``...C8T6``.

    KiCad uses the x suffix to cover several variants with different
    packages and temperature grades. Merging them would assert an
    equivalence this code cannot support.
    """
    a, b = _Fake("aaa"), _Fake("zzz")
    a.search = lambda q, limit=20: [PartHit(provider="aaa", part_id="a1", mpn="STM32F103C8T6")]
    b.search = lambda q, limit=20: [PartHit(provider="zzz", part_id="z1", mpn="STM32F103C8Tx")]
    only_fakes(a, b)

    groups = search_all("stm32")["by_mpn"]
    assert len(groups) == 2, (
        "wildcard and specific part numbers were merged; that claims an "
        "equivalence between a family placeholder and one variant"
    )


# ---------------------- downloading artefacts ------------------------


def test_every_provider_declares_what_it_yields():
    """Whether a hit is USABLE depends on the format it comes in.

    This server converts EasyEDA payloads to Altium but has NO
    KiCad->Altium path, so a kicad-only provider is a dead end for an
    Altium user. Making that visible before they spend time on a hit is
    the difference between a limitation and a trap.
    """
    for provider in available_providers():
        formats = getattr(provider, "formats", None)
        usable = getattr(provider, "usable_in", None)
        native = getattr(provider, "native_to", ())
        kind = getattr(provider, "kind", "library")
        assert kind in ("library", "catalogue"), (
            f"{provider.name} declares an unknown kind {kind!r}"
        )
        if kind == "catalogue":
            # A catalogue yields identity and a datasheet, never
            # geometry. Declaring a format here would be a category
            # error, and would put the hit in front of an importer that
            # has nothing to import.
            assert not formats and not native, (
                f"{provider.name} is a catalogue yet declares formats or "
                f"native_to; a source that ships files is a library"
            )
        else:
            assert formats or native, (
                f"{provider.name} declares neither formats nor native_to; "
                "a source must say what it yields, or that its parts are "
                "already in a backend's own format"
            )
        assert usable, f"{provider.name} declares no usable_in"
        for backend in usable:
            assert backend in ("altium", "kicad"), (
                f"{provider.name} claims an unknown backend {backend!r}"
            )


def test_no_provider_is_consulted_only_when_another_comes_back_thin(only_fakes):
    """A fallback is a ranking wearing a different name.

    The fan-out must query every source unconditionally, so that a
    source cannot become "the one that answers when nothing else did",
    which is precisely the position a default endpoint could otherwise
    create.
    """
    from eda_agent.libimport.providers import search_all

    result = search_all("anything", 20)
    assert set(result["providers"]) == {p.name for p in available_providers()}, (
        "every provider must report a status, whether or not the others found anything"
    )


def test_the_readme_table_lists_every_provider_with_its_real_kind():
    """The README states the provider set; so does the code.

    A fact stated in two places with nothing enforcing agreement is the
    defect shape that keeps surfacing in this project. Here the drift is
    especially quiet: a provider added to the registry but missing from
    the table is invisible to anyone reading the docs, and a table row
    whose `kind` disagrees with the class sends the reader looking for a
    symbol that a catalogue never had.
    """
    import re

    from tests import documentation_set

    # The provider table moved out of the README into PART_SOURCING when
    # the README was split, so the whole prose set is read rather than
    # one file.
    readme = documentation_set.prose_text()

    # Only the provider table: rows whose second cell is the kind.
    documented = {
        match.group(1): match.group(2)
        for match in re.finditer(
            r"^\|\s*`(\w+)`\s*\|\s*(library|catalogue)\s*\|", readme, re.MULTILINE
        )
    }
    assert documented, "the provider table is missing or reshaped"

    for provider in available_providers():
        assert provider.name in documented, (
            f"{provider.name} is registered but absent from the README provider table"
        )
        kind = getattr(provider, "kind", "library")
        assert documented[provider.name] == kind, (
            f"README calls {provider.name} a {documented[provider.name]}, the code says {kind}"
        )

    extra = set(documented) - {p.name for p in available_providers()}
    assert not extra, f"the README documents providers that are not registered: {sorted(extra)}"


def test_the_readme_names_the_env_var_each_catalogue_actually_reads():
    """A credential name is useless if it is the wrong one.

    The variable in the docs is what the user exports; the variable in
    the code is what gets read. Nothing else connects them, and a typo
    presents as "this provider never works" with no clue why.
    """
    import re

    from tests import documentation_set

    readme = documentation_set.prose_text()

    for provider in available_providers():
        for var in getattr(provider, "env_vars", ()):
            # Word-boundary, not substring. A README that documented
            # TME_SECRET_KEY while the code read TME_SECRET would
            # satisfy a plain `in` check and still leave the user
            # exporting a variable nothing reads.
            assert re.search(rf"\b{re.escape(var)}\b", readme), (
                f"{provider.name} reads {var} but the README never "
                f"names it exactly, so nobody can enable this source"
            )


def test_altium_usability_matches_the_converters_that_exist():
    """A provider may only claim Altium if a conversion path exists.

    The claim has to be tied to a converter that is registered, not to
    an intention: a provider advertising Altium usability for a format
    nothing reads sends the user down a path that dead-ends.
    """
    from eda_agent.libimport.providers.base import ALTIUM_CONVERTIBLE_FORMATS

    for provider in available_providers():
        if "altium" not in getattr(provider, "usable_in", ()):
            continue
        if getattr(provider, "kind", "library") == "catalogue":
            # Nothing is converted because nothing is yielded: the
            # usable_in claim covers the IDENTITY, which is tool-neutral.
            # Guarded rather than waved through, so a catalogue cannot
            # quietly start advertising files.
            assert not getattr(provider, "formats", ()), (
                f"{provider.name} is a catalogue yet yields formats"
            )
            continue
        if "altium" in getattr(provider, "native_to", ()):
            # Already an Altium symbol, so there is no conversion to
            # dead-end in. Nativeness must be DECLARED, not inferred
            # from an empty formats tuple, or omitting formats would
            # become a way around this check.
            assert not getattr(provider, "formats", ()), (
                f"{provider.name} claims to be native to Altium yet also "
                "yields files to convert; it must be one or the other"
            )
            continue
        formats = set(getattr(provider, "formats", ()))
        convertible = formats & set(ALTIUM_CONVERTIBLE_FORMATS)
        assert convertible, (
            f"{provider.name} claims Altium usability but none of its "
            f"formats {sorted(formats)} appears in "
            f"ALTIUM_CONVERTIBLE_FORMATS; the claim must point at a "
            f"converter that exists"
        )


def test_every_declared_converter_is_a_registered_tool():
    """The converter map must name real tools, not intentions.

    A renamed or removed importer would otherwise leave a provider
    advertising a path that no longer exists.
    """
    from eda_agent.libimport.providers.base import ALTIUM_CONVERTIBLE_FORMATS
    from eda_agent.tools import register_tools
    from eda_agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_tools(registry, "full")
    for fmt, tool in ALTIUM_CONVERTIBLE_FORMATS.items():
        assert tool in registry, (
            f"format {fmt} claims converter {tool}, which is not a registered tool"
        )


def test_a_format_with_no_converter_is_never_advertised():
    """Absence of a converter has to read as absence, not as silence.

    An empty ``import_with`` is the honest answer for a format nothing
    reads. Falling back to some default importer would be worse than
    saying nothing, because the caller would act on it.
    """
    from eda_agent.libimport.providers import _describe

    class _Fake:
        name = "fake"
        formats = ("some_format_nothing_reads",)
        usable_in = ("kicad",)

    out = _describe(PartHit(provider="fake", part_id="X"), _Fake())
    assert out["import_with"] == []


def test_import_with_only_ever_names_registered_tools():
    """Guards the whole surface, not just the one constant.

    ``import_with`` is what an agent acts on directly, so a stale entry
    would produce a call to a tool that does not exist.
    """
    from eda_agent.tools import register_tools
    from eda_agent.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_tools(registry, "full")

    for provider in available_providers():
        out = _describe_for(provider)
        for tool in out:
            assert tool in registry, (
                f"provider {provider.name} advertises {tool}, which is not a registered tool"
            )


def _describe_for(provider) -> list:
    from eda_agent.libimport.providers import _describe

    hit = PartHit(provider=provider.name, part_id="X")
    return _describe(hit, provider)["import_with"]


# ------------------ symbol-to-whole-part resolution ------------------


@pytest.fixture
def fake_kicad_tree(tmp_path, monkeypatch):
    """A miniature KiCad install, so these tests need no real one."""
    symbols = tmp_path / "symbols"
    footprints = tmp_path / "footprints"
    (footprints / "PKG.pretty").mkdir(parents=True)
    symbols.mkdir()

    def symbol(name, footprint_ref):
        ref = f'(property "Footprint" "{footprint_ref}" (at 0 0 0))'
        return (
            f'  (symbol "{name}"\n'
            f'    (property "Reference" "U" (at 0 0 0))\n'
            f"    {ref}\n"
            f'    (symbol "{name}_1_1"\n'
            f"      (pin input line (at -5.08 0 0) (length 2.54)\n"
            f'        (name "A") (number "1")))\n'
            f"  )"
        )

    (symbols / "LIB.kicad_sym").write_text(
        "(kicad_symbol_lib (version 20251024) (generator t)\n"
        + symbol("HAS_FP", "PKG:REAL")
        + "\n"
        + symbol("MISSING_FP", "PKG:NOT_INSTALLED")
        + "\n"
        + symbol("NO_FP", "")
        + "\n"
        + symbol("TRAVERSAL", "../outside:SECRET")
        + "\n)",
        encoding="utf-8",
    )
    body = (
        '(footprint "F" (layer "F.Cu")\n  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    (footprints / "PKG.pretty" / "REAL.kicad_mod").write_text(body, encoding="utf-8")
    # A real file the traversal reference would reach, so the guard is
    # what stops it rather than the target happening not to exist.
    outside = tmp_path / "outside.pretty"
    outside.mkdir()
    (outside / "SECRET.kicad_mod").write_text(body, encoding="utf-8")

    monkeypatch.setenv("EDA_AGENT_KICAD_SYMBOL_DIR", str(symbols))
    monkeypatch.setenv("EDA_AGENT_KICAD_FOOTPRINT_DIR", str(footprints))
    return tmp_path
