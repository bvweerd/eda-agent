# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Bastiaan van Weerd
"""dblib_direct: the DbLib read from Python instead of row by row in Altium.

The pure parts (the .DbLib file, the connection string, quoting, which
column is the key) run everywhere. The read itself runs against a small
Access database built for the test, where Windows has the ACE provider.
"""

from __future__ import annotations

import os
import sys

import pytest

from eda_agent import dblib_direct as dd
from tests.support import RecordingBridge

DBLIB_TEXT = """[OutputDatabaseLinkFile]
Version=1.1
[DatabaseLinks]
ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source=D:\\Shared\\Old\\Parts.mdb;Persist Security Info=False
LeftQuote=[
RightQuote=]
QuoteTableNames=1
LibraryDatabasePath=Parts.mdb
DatabasePathRelative=1
[Table1]
SchemaName=
TableName=Resistors
Enabled=True
UserWhere=0
UserWhereText=
[Table2]
SchemaName=
TableName=Old Stuff
Enabled=False
UserWhere=0
UserWhereText=
[FieldMap1]
Options=FieldName=Resistors.Symbol|TableNameOnly=Resistors|FieldNameOnly=Symbol|FieldType=1|ParameterName=[Library Ref]|VisibleOnAdd=False
"""


@pytest.fixture
def dblib(tmp_path):
    p = tmp_path / "Parts.DbLib"
    p.write_text(DBLIB_TEXT, encoding="utf-8")
    return str(p)


def test_the_definition_is_read_from_the_file(dblib):
    d = dd.load_definition(dblib)
    assert d.table_names() == ["Resistors", "Old Stuff"]
    assert d.find_table("resistors") == "Resistors"
    assert d.table_attr("Old Stuff", "Enabled") == "False"
    assert d.mapped_field("Resistors", "[Library Ref]") == "Symbol"
    assert d.g("LeftQuote") == "["


def test_a_stale_data_source_gives_way_to_the_database_beside_the_dblib(dblib):
    conn = dd.connection_for_read(dd.load_definition(dblib))
    want = os.path.join(os.path.dirname(dblib), "Parts.mdb")
    assert f"Data Source={want}" in conn
    assert "Shared" not in conn
    assert "Mode=Read" in conn


def test_a_quoted_value_keeps_its_semicolon():
    pairs = dd._split_conn("Provider=X;Data Source=\"C:\\a;b\\c.mdb\";Pwd='x;y'")
    assert pairs == [("Provider", "X"), ("Data Source", "C:\\a;b\\c.mdb"), ("Pwd", "x;y")]


@pytest.mark.parametrize(
    "name,ok",
    [
        ("Resistors", "[Resistors]"),
        ("Power Management", "[Power Management]"),
        ("a]b", ""),
        ("x;DROP", ""),
        ("it's", ""),
        (" pad", ""),
        ("", ""),
    ],
)
def test_identifiers_are_quoted_or_refused(name, ok):
    assert dd.quote_ident(name, "[", "]") == ok


def test_without_a_quote_pair_only_plain_names_pass():
    assert dd.quote_ident("Parts_1", "", "") == "Parts_1"
    assert dd.quote_ident("Two Words", "", "") == ""


def test_the_key_column_falls_back_like_altium(dblib):
    d = dd.load_definition(dblib)
    assert dd.key_field(d, ["ID", "Part Number"], "Resistors") == (
        "Part Number",
        "part_number_column",
    )
    assert dd.key_field(d, ["ID", "Value"], "Resistors") == ("ID", "first_column")


SVN_TABLE = """[DatabaseLinks]
ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source=Parts.mdb
LeftQuote=[
RightQuote=]
[Table1]
SchemaName=
TableName=Capacitors
Enabled=True
Key={key}
UserWhere=1
UserWhereText=[PartID] = '{{PartID}}'
"""


@pytest.mark.parametrize("key_line", ["IPN", "[IPN]"])
def test_the_key_setting_wins_over_a_where_clause_on_another_column(tmp_path, key_line):
    # An SVNDbLib with Key=IPN whose where clause matches on PartID: Altium
    # places by IPN, so a search must hand out the IPN, not the PartID.
    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(SVN_TABLE.format(key=key_line), encoding="utf-8")
    d = dd.load_definition(str(p))
    cols = ["PartID", "IPN", "Description"]
    assert dd.key_field(d, cols, "Capacitors") == ("IPN", "key_setting")


def test_without_a_key_setting_the_where_clause_names_the_key(tmp_path):
    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(SVN_TABLE.replace("Key={key}\n", ""), encoding="utf-8")
    d = dd.load_definition(str(p))
    assert dd.key_field(d, ["PartID", "IPN"], "Capacitors") == ("PartID", "where_clause")


FIELD_MAP_KEY = """[DatabaseLinks]
ConnectionString=Provider=MSDASQL.1;Data Source=Parts
[Table1]
SchemaName=
TableName=parts_flat
Enabled=True
UserWhere=0
UserWhereText=
[FieldMap1]
Options=FieldName=parts_flat.IPN|TableNameOnly=parts_flat|FieldNameOnly=IPN|FieldType=0|ParameterName=IPN|VisibleOnAdd=False
[FieldMap2]
Options=FieldName=parts_flat.Symbol|TableNameOnly=parts_flat|FieldNameOnly=Symbol|FieldType=1|ParameterName=[Library Ref]|VisibleOnAdd=False
"""


def test_without_a_key_line_the_field_map_marks_the_key(tmp_path):
    # Altium saves an SVNDbLib with no Key= line: the key is the field map
    # entry with FieldType=0, and Altium places by it. The first column
    # (PartID) is not the key.
    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(FIELD_MAP_KEY, encoding="utf-8")
    d = dd.load_definition(str(p))
    assert d.key_mapped_field("parts_flat") == "IPN"
    assert dd.key_field(d, ["PartID", "IPN", "Symbol"], "parts_flat") == ("IPN", "field_map_key")


def test_a_key_line_still_wins_over_the_field_map(tmp_path):
    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(
        FIELD_MAP_KEY.replace("Enabled=True\n", "Enabled=True\nKey=PartID\n"), encoding="utf-8"
    )
    d = dd.load_definition(str(p))
    assert dd.key_field(d, ["PartID", "IPN"], "parts_flat") == ("PartID", "key_setting")


def test_values_read_like_asstring():
    assert dd.as_string(None) == ""
    assert dd.as_string(8.0) == "8"
    assert dd.as_string(0.5) == "0.5"
    assert dd.as_string(True) == "True"


def test_switched_off_it_answers_nothing(dblib, monkeypatch):
    monkeypatch.setenv("EDA_AGENT_DBLIB_DIRECT", "0")
    assert dd.search(dblib, "x") is None
    assert dd.get_record(dblib, "Resistors", "R1") is None


def test_a_missing_file_is_left_to_altium(tmp_path):
    assert dd.search(str(tmp_path / "nope.DbLib"), "x") is None


def _make_access_db(path):
    try:
        import win32com.client

        cat = win32com.client.Dispatch("ADOX.Catalog")
        cat.Create(f"Provider=Microsoft.ACE.OLEDB.12.0;Data Source={path}")
        conn = cat.ActiveConnection
    except Exception:  # noqa: BLE001 - no provider: skipped
        pytest.skip("no ACE OLEDB provider on this machine")
    conn.Execute(
        "CREATE TABLE [Resistors] ([ID] INTEGER, [Part Number] TEXT(50), "
        "[Description] TEXT(100), [Symbol] TEXT(50), [Library Path] TEXT(100), "
        "[Footprint Ref] TEXT(50), [Footprint Path] TEXT(100))"
    )
    conn.Execute("CREATE TABLE [Old Stuff] ([ID] INTEGER, [Description] TEXT(100))")
    for i in range(1, 301):
        conn.Execute(
            f"INSERT INTO [Resistors] VALUES ({i}, 'R-{i:04d}', "
            f"'RES {i}k 0402', 'RES', 'R.SchLib', 'R0402', 'R.PcbLib')"
        )
    conn.Execute("INSERT INTO [Old Stuff] VALUES (1, 'RES 1k old')")
    conn.Close()


@pytest.mark.skipif(sys.platform != "win32", reason="ADO is Windows only")
def test_search_and_record_against_a_real_database(dblib):
    _make_access_db(os.path.join(os.path.dirname(dblib), "Parts.mdb"))

    r = dd.search(dblib, "res 12k")
    assert r is not None and r["reader"] == "python_ado"
    assert [h["key"] for h in r["results"]] == ["R-0012"]
    hit = r["results"][0]
    assert hit["symbol_ref"] == "RES" and hit["symbol_library"] == "R.SchLib"
    assert hit["footprints"] == [{"ref": "R0402", "library": "R.PcbLib"}]
    assert hit["matched_field"] == "Description"
    # The switched-off table is skipped unless named.
    assert r["libraries"][0]["tables_searched"] == ["Resistors"]
    assert dd.search(dblib, "old", table="Old Stuff")["count"] == 1

    capped = dd.search(dblib, "zzz", max_rows=100)
    assert capped["rows_scanned"] == 100 and capped["scan_capped"] is True
    limited = dd.search(dblib, "RES", limit=5)
    assert limited["count"] == 5 and limited["truncated"] is True
    unknown = dd.search(dblib, "RES", fields=("Nope", "Description"), limit=1)
    assert unknown["libraries"][0]["unknown_fields"] == [{"table": "Resistors", "field": "Nope"}]

    rec = dd.get_record(dblib, "resistors", "r-0007")
    assert rec["found"] and rec["lookup"] == "parameter"
    assert rec["table"] == "Resistors" and rec["key_field"] == "Part Number"
    assert rec["fields"]["Description"] == "RES 7k 0402"
    assert dd.get_record(dblib, "Resistors", "R-9999")["found"] is False
    by_id = dd.get_record(dblib, "Resistors", "42", key_field_override="ID")
    assert by_id["found"] and by_id["fields"]["Part Number"] == "R-0042"
    assert (
        dd.get_record(dblib, "Resistors", "x", key_field_override="Nope")["error"]
        == "KEY_FIELD_UNKNOWN"
    )


def test_a_non_access_connection_string_is_sent_as_written(tmp_path):
    conn = "Provider=MSDASQL.1;Extended Properties=DRIVER={MySQL ODBC 8.0};SERVER=db;PWD={p;w}"
    p = tmp_path / "Odbc.DbLib"
    p.write_text(f"[DatabaseLinks]\nConnectionString={conn}\n", encoding="utf-8")
    assert dd.connection_for_read(dd.load_definition(str(p))) == conn


@pytest.mark.parametrize(
    "raw",
    [
        b"[DatabaseLinks]\r\nConnectionString=x\x81y\r\n[Table1]\r\nTableName=T\r\n",
        "[DatabaseLinks]\r\nConnectionString=xy\r\n[Table1]\r\nTableName=T\r\n".encode("utf-16"),
    ],
)
def test_any_encoding_reads(tmp_path, raw):
    p = tmp_path / "Enc.DbLib"
    p.write_bytes(raw)
    assert dd.load_definition(str(p)).table_names() == ["T"]


# The search loop without Windows: a recordset that hands rows out the way
# ADO's GetRows does (column-major, at most n at a time) and counts them.


class _Field:
    def __init__(self, name):
        self.Name = name


class _Fields:
    def __init__(self, cols):
        self._cols = cols
        self.Count = len(cols)

    def Item(self, i):
        return _Field(self._cols[i])


class _Recordset:
    def __init__(self, cols, rows, log):
        self.Fields = _Fields(cols)
        self._rows, self._at, self._log = rows, 0, log

    @property
    def EOF(self):
        return self._at >= len(self._rows)

    def GetRows(self, n):
        part = self._rows[self._at : self._at + n]
        self._at += len(part)
        self._log.append(len(part))
        return tuple(tuple(r[c] for r in part) for c in range(self.Fields.Count))

    def Close(self):
        pass


class _FakeAdo:
    def __init__(self, tables, log, refuse=()):
        self.tables, self.log, self.refuse = tables, log, refuse

    def open_read(self, qtable):
        if qtable in self.refuse:
            raise RuntimeError("query refused")
        cols, rows = self.tables[qtable]
        return dd._Reader(_Recordset(cols, rows, self.log))

    def close(self):
        pass


@pytest.fixture
def fake_ado(monkeypatch, dblib):
    import types

    monkeypatch.setattr(dd.sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        types.SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    cols = ["ID", "Part Number", "Description", "Symbol"]
    rows = [(i, f"R-{i:04d}", f"RES {i}k", "RES") for i in range(1, 2001)]
    log: list[int] = []
    state = {"refuse": ()}
    monkeypatch.setattr(
        dd, "_open", lambda d: _FakeAdo({"[Resistors]": (cols, rows)}, log, state["refuse"])
    )
    return log, state


def test_a_search_that_fills_its_limit_reads_one_chunk(fake_ado, dblib):
    log, _ = fake_ado
    r = dd.search(dblib, "res", limit=3)
    assert [h["key"] for h in r["results"]] == ["R-0001", "R-0002", "R-0003"]
    assert r["rows_scanned"] == 3 and log == [dd._CHUNK]


def test_a_capped_scan_reads_no_further_than_its_cap(fake_ado, dblib):
    log, _ = fake_ado
    r = dd.search(dblib, "zzz", max_rows=1200)
    assert r["rows_scanned"] == 1200 and r["scan_capped"] is True
    assert sum(log) == 1200
    whole = dd.search(dblib, "zzz")
    assert whole["rows_scanned"] == 2000 and whole["scan_capped"] is False


def test_a_table_this_read_cannot_open_goes_to_altium(fake_ado, dblib):
    _, state = fake_ado
    state["refuse"] = ("[Resistors]",)
    assert dd.search(dblib, "res") is None


SVNDBLIB_TEXT = """[OutputDatabaseLinkFile]
Version=1.1
[DatabaseLinks]
ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source=C:\\\\elsewhere\\\\Parts.accdb
LeftQuote=[
RightQuote=]
QuoteTableNames=1
LibraryDatabasePath=Parts.accdb
DatabasePathRelative=1
[SVNLinks]
RepositoryURL=svn://svn.example.com/libs
SymbolsDir=Symbols
FootprintsDir=Footprints
[Table1]
SchemaName=
TableName=Capacitors
Enabled=True
Key=IPN
UserWhere=1
UserWhereText=[PartID] = '{PartID}'
[FieldMap1]
Options=FieldName=Capacitors.Symbol|TableNameOnly=Capacitors|FieldNameOnly=Symbol|ParameterName=[Library Ref]
"""


def test_an_svndblib_reads_like_a_dblib(tmp_path):
    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(SVNDBLIB_TEXT, encoding="utf-8")
    d = dd.load_definition(str(p))
    assert d.table_names() == ["Capacitors"]
    assert d.mapped_field("Capacitors", "[Library Ref]") == "Symbol"
    assert dd.key_field(d, ["PartID", "IPN", "Symbol"], "Capacitors") == ("IPN", "key_setting")
    conn = dd.connection_for_read(d)
    assert f"Data Source={os.path.join(str(tmp_path), 'Parts.accdb')}" in conn


def test_an_svndblib_search_hands_out_the_ipn(monkeypatch, tmp_path):
    import types

    p = tmp_path / "Parts.SVNDbLib"
    p.write_text(SVNDBLIB_TEXT, encoding="utf-8")
    monkeypatch.setattr(dd.sys, "platform", "win32")
    monkeypatch.setitem(
        sys.modules,
        "pythoncom",
        types.SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None),
    )
    cols = ["PartID", "IPN", "Description", "Symbol"]
    rows = [(17, "A1CC00197", "CAP 100n 0402", "CAP")]
    monkeypatch.setattr(dd, "_open", lambda d: _FakeAdo({"[Capacitors]": (cols, rows)}, []))
    hit = dd.search(str(p), "100n")["results"][0]
    assert (hit["key"], hit["key_field"], hit["symbol_ref"]) == ("A1CC00197", "IPN", "CAP")


def test_an_installed_svndblib_is_searched(monkeypatch, tmp_path):
    import asyncio

    from eda_agent.tools import library as lib_tools

    seen = []

    async def fake_answer(fn, path, *args):
        seen.append(path)
        return {"results": [], "rows_scanned": 0, "libraries": []}

    def _Bridge():
        return RecordingBridge(
            default={
                "libraries": [
                    {"library_path": "C:\\libs\\Parts.SVNDbLib", "library_type": "unknown"},
                    {"library_path": "C:\\libs\\Old.DbLib", "library_type": "database"},
                    {"library_path": "C:\\libs\\R.SchLib", "library_type": "source"},
                ]
            }
        )

    monkeypatch.setattr(lib_tools.dblib_direct, "enabled", lambda: True)
    monkeypatch.setattr(lib_tools.dblib_direct, "answer", fake_answer)
    out = asyncio.run(lib_tools._search_dblibs_direct(_Bridge(), "x", None, None, (), 10, 100))
    assert out is not None
    assert seen == [r"C:\libs\Parts.SVNDbLib", r"C:\libs\Old.DbLib"]
