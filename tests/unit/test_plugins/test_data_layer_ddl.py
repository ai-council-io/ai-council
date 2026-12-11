"""Unit tests for Data Layer DDL parser."""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.data_layer.ddl_parser import parse_ddl_files, parse_ddl_source


class TestDDLParsing:
    def test_basic_create_table(self) -> None:
        sql = """\
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL UNIQUE
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.orm == "ddl"
        cols = {c.name: c for c in t.columns}
        assert cols["id"].is_primary_key is True
        assert cols["name"].is_nullable is False
        assert cols["email"].is_indexed is True  # UNIQUE

    def test_foreign_key_constraint(self) -> None:
        sql = """\
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        assert len(tables) == 1
        assert tables[0].foreign_keys == [("user_id", "users", "id")]

    def test_multiple_tables(self) -> None:
        sql = """\
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name VARCHAR(255)
            );

            CREATE TABLE books (
                id INTEGER PRIMARY KEY,
                title VARCHAR(255)
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        assert len(tables) == 2
        names = {t.name for t in tables}
        assert names == {"users", "books"}

    def test_if_not_exists(self) -> None:
        sql = """\
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        assert len(tables) == 1
        assert tables[0].name == "products"

    def test_serial_type(self) -> None:
        sql = """\
            CREATE TABLE items (
                id SERIAL,
                name TEXT
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        cols = {c.name: c for c in tables[0].columns}
        assert cols["id"].is_primary_key is True
        assert cols["id"].has_default is True

    def test_default_value(self) -> None:
        sql = """\
            CREATE TABLE settings (
                id INTEGER PRIMARY KEY,
                value TEXT DEFAULT 'hello',
                active BOOLEAN DEFAULT true
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        cols = {c.name: c for c in tables[0].columns}
        assert cols["value"].has_default is True
        assert cols["active"].has_default is True

    def test_type_normalization(self) -> None:
        sql = """\
            CREATE TABLE types_test (
                id BIGSERIAL PRIMARY KEY,
                name CHARACTER VARYING(255),
                price DECIMAL(10,2),
                data JSONB,
                created TIMESTAMPTZ
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        cols = {c.name: c for c in tables[0].columns}
        assert cols["id"].data_type == "bigint"
        assert cols["data"].data_type == "jsonb"

    def test_named_constraint(self) -> None:
        sql = """\
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL,
                CONSTRAINT fk_user FOREIGN KEY (user_id) REFERENCES users(id)
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        assert tables[0].foreign_keys == [("user_id", "users", "id")]

    def test_separate_primary_key(self) -> None:
        sql = """\
            CREATE TABLE tags (
                id INTEGER NOT NULL,
                name TEXT NOT NULL,
                PRIMARY KEY (id)
            );
        """
        tables = parse_ddl_source(textwrap.dedent(sql), "test")
        cols = {c.name: c for c in tables[0].columns}
        assert cols["id"].is_primary_key is True
        assert cols["id"].is_nullable is False

    def test_parse_ddl_files(self, tmp_path: Path) -> None:
        sql_file = tmp_path / "schema.sql"
        sql_file.write_text("""\
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    name VARCHAR(255)
);
""")
        tables = parse_ddl_files(tmp_path, "test")
        assert len(tables) == 1
        assert tables[0].name == "users"


class TestATableEndsWhereItsParenthesesClose:
    """A MySQL dump ends a table with its options — `) ENGINE=InnoDB DEFAULT CHARSET=utf8;` — not `);`.

    The parser read a body as everything up to the next `)` followed by `;`, so a dump's first table
    swallowed the tables after it: their columns became its own and the tables themselves were never
    seen. Measured 2026-10-06 on huge-crm (`src/db-update/init.sql`, 206 `CREATE TABLE`): 36 tables carried
    other tables' columns (`aod_index_audit` 767 columns, `created_by` 48 times), 3 366 Column rows a run
    written over one another.
    """

    _DUMP = textwrap.dedent("""\
        DROP TABLE IF EXISTS `accounts`;
        /*!40101 SET character_set_client = utf8 */;
        CREATE TABLE `accounts` (
          `id` char(36) NOT NULL,
          `name` varchar(150) DEFAULT NULL,
          `annual_revenue` decimal(26,6) DEFAULT NULL,
          `note` varchar(10) DEFAULT ')',
          PRIMARY KEY (`id`),
          KEY `idx_accnt_name` (`name`,`id`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8;
        /*!40101 SET character_set_client = @saved_cs_client */;
        CREATE TABLE `accounts_audit` (
          `id` char(36) NOT NULL,
          `parent_id` char(36) NOT NULL,
          PRIMARY KEY (`id`)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8;
        INSERT INTO `accounts` VALUES ('1','a',1.0,'x');
        CREATE TABLE plain (id INTEGER PRIMARY KEY);
    """)

    def test_every_table_is_read_with_its_own_columns(self) -> None:
        tables = {t.name: [c.name for c in t.columns] for t in parse_ddl_source(self._DUMP, "test")}

        assert tables == {
            "accounts": ["id", "name", "annual_revenue", "note"],
            "accounts_audit": ["id", "parent_id"],
            "plain": ["id"],
        }

    def test_a_primary_key_written_after_the_columns_still_marks_them(self) -> None:
        audit = next(t for t in parse_ddl_source(self._DUMP, "test") if t.name == "accounts_audit")

        assert [c.name for c in audit.columns if c.is_primary_key] == ["id"]

    def test_a_quoted_column_name_is_read_whole(self) -> None:
        # huge-crm `BI VIEW 5670.sql`: `Opportunity ID` and `Opportunity Name` were both read as `Opportunity`.
        sql = (
            "CREATE TABLE europe_bi\n(\n"
            "    `Pitch/Start Date` VARCHAR(255) CHARACTER SET utf8 NULL,\n"
            "    `Opportunity ID` CHAR(36) NOT NULL PRIMARY KEY,\n"
            "    `Opportunity Name` VARCHAR(255) NULL,\n"
            "    \"Account Name\" VARCHAR(255) NULL,\n"
            "    plain INT\n);\n"
        )
        (table,) = parse_ddl_source(sql, "test")

        assert [(c.name, c.data_type, c.is_primary_key) for c in table.columns] == [
            ("Pitch/Start Date", "varchar", False),
            ("Opportunity ID", "char", True),
            ("Opportunity Name", "varchar", False),
            ("Account Name", "varchar", False),
            ("plain", "integer", False),
        ]
