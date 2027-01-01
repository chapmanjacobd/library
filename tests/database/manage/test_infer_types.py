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
