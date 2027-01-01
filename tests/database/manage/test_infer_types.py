import pytest

from library.database.manage import infer_types


def test_infer_types_detects_numeric_column(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "sample.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, count VARCHAR)")
        connection.execute("INSERT INTO items VALUES (1, '12'), (2, '34')")
        inferred = infer_types.infer_column_types(connection, "items", 100)

    assert inferred["count"][0][0] == "UTINYINT"
    assert "id" not in inferred


def test_alter_statement_skips_columns_with_matching_type():
    inferred = {"count": [("UTINYINT", 2)]}
    column_types = {"count": "VARCHAR"}

    assert infer_types.generate_alter_statements("items", inferred, column_types) == [
        "ALTER TABLE items ALTER count TYPE UTINYINT;"
    ]
    matching = infer_types.generate_alter_statements("items", inferred, {"count": "UTINYINT"})
    assert matching == []


def test_create_mode_includes_string_and_blob_types():
    duckdb = pytest.importorskip("duckdb")
    connection = duckdb.connect()
    connection.execute("CREATE TABLE items (payload VARCHAR)")
    connection.execute("INSERT INTO items VALUES ('abc'), ('def')")

    alter_inferred = infer_types.infer_column_types(connection, "items", 100)
    create_inferred = infer_types.infer_column_types(connection, "items", 100, include_string_types=True)

    assert alter_inferred["payload"][0] == ("VARCHAR", 0)
    assert create_inferred["payload"][0][0] == "VARCHAR"
    assert create_inferred["payload"][0][1] == 2


def test_infer_types_prints_report_and_prompts_before_applying(tmp_path, monkeypatch, capsys):
    import sys

    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "sample.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE items (count VARCHAR)")
        connection.execute("INSERT INTO items VALUES ('12'), ('34')")

    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr(sys, "argv", ["library", str(database), "items"])

    infer_types.infer_types()

    output = capsys.readouterr().out
    assert "Top 3 inferred types for each column:" in output
    assert "Column: count" in output
    assert prompts == ["\nDo you want to execute these statements? (y/n): "]
    assert "Statements executed successfully." in output
    with duckdb.connect(str(database)) as connection:
        column_type = connection.execute(
            "SELECT data_type FROM duckdb_columns() WHERE table_name = 'items' AND column_name = 'count'"
        ).fetchone()[0]
    assert column_type == "UTINYINT"


def test_infer_types_apply_without_confirm_skips_prompt(tmp_path, monkeypatch, capsys):
    import sys

    duckdb = pytest.importorskip("duckdb")
    database = tmp_path / "sample.duckdb"
    with duckdb.connect(str(database)) as connection:
        connection.execute("CREATE TABLE items (count VARCHAR)")
        connection.execute("INSERT INTO items VALUES ('12'), ('34')")

    def fail_prompt(_prompt):
        raise AssertionError("prompt should not be shown")

    monkeypatch.setattr("builtins.input", fail_prompt)
    monkeypatch.setattr(sys, "argv", ["library", "--apply", "--no-confirm", str(database), "items"])

    infer_types.infer_types()

    assert "Statements executed successfully." in capsys.readouterr().out
