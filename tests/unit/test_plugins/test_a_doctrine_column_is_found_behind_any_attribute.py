"""A Doctrine column is a column whatever attributes, comments and types stand around it (ADR-204).

The PHP reader matched `#[ORM\\Column(…)]` with one pattern that read the attribute's argument up to
its FIRST `)` and expected `#[ORM\\Column(…)] <visibility> ?Type $name` right after it — the class of
error that lost 27 of keycloak's 77 JPA tables. Measured 2026-10-30 on the stand's copy of
big-crm (HEAD 0a456e18d2), its four Doctrine entities, 75 `#[ORM\\Column]` attributes:

    users        41 of 44 columns, primary key not found   (`string|bool|null $isAdmin` x 3 lost;
                                                            `#[ORM\\Id()]` stands after the Column)
    files        10 of 12                                   (`?\\DateTimeImmutable $dateEntered` x 2)
    tus_uploads  12 of 14                                   (the same two)
    phones        5 of  5, 0 of 4 key columns found          (the key was read as "a column named id")

and every `users` column named after the PHP property (`userHash`) where the attribute says
`name: "user_hash"`. Nested brackets in an argument did not occur there; the cases below that carry
them are the recorded defect, the rest are what the same pattern lost on real code.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.data_layer.php_orm import parse_php_orm_files
from ai_council_plugins.data_layer.python_orm import ColumnInfo, TableInfo


def _write(project: Path, relpath: str, content: str) -> Path:
    path = project / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return path


def _tables(project: Path, *files: Path) -> dict[str, TableInfo]:
    return {t.name: t for t in parse_php_orm_files(list(files), project, "p")}


def _entity(project: Path, body: str, head: str = "#[ORM\\Entity]\n#[ORM\\Table(name: 'things')]") -> TableInfo:
    """One entity class `Thing` with ``body`` as its members, read back as its table."""
    source = (
        "<?php\nnamespace App\\Entity;\n\nuse Doctrine\\ORM\\Mapping as ORM;\n"
        "use Doctrine\\DBAL\\Types\\Types;\n\n"
        f"{textwrap.dedent(head)}\nclass Thing\n{{\n{textwrap.indent(textwrap.dedent(body), '    ')}}}\n"
    )
    path = project / "src/Entity/Thing.php"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    tables = _tables(project, path)
    assert len(tables) == 1, f"expected one table, got {sorted(tables)}"
    return next(iter(tables.values()))


def _columns(table: TableInfo) -> dict[str, ColumnInfo]:
    return {c.name: c for c in table.columns}


ID = """\
#[ORM\\Id]
#[ORM\\Column(type: 'integer')]
private int $id;
"""


class TestTheRecordedCase:
    """What follows the parentheses is what a reader that stops at the first `)` cannot see."""

    def test_a_column_whose_options_hold_parentheses_is_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(options: ['comment' => 'id (uuid)'], name: 'ref_code', type: 'text')]
            private string $ref;
        """)
        assert _columns(table)["ref_code"].data_type == "text"

    def test_a_string_spanning_lines_with_a_parenthesis_closes_nothing(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(options: ["comment" => "first line )
                second line"], type: 'text')]
            private string $notes;
        """)
        assert _columns(table)["notes"].data_type == "text"

    def test_parentheses_outside_any_string_close_only_their_own(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID, head="""\
            #[ORM\\Entity]
            #[ORM\\Table(indexes: [new ORM\\Index(columns: ['code'])], name: 'things_v2')]""")
        assert table.name == "things_v2"


class TestCommentsAndStrings:
    def test_a_hash_comment_with_a_parenthesis_does_not_break_the_attribute(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(
                type: 'string', # length (in characters)
                length: 20,
            )]
            private string $code;
        """)
        assert "code" in _columns(table)

    def test_a_commented_out_column_is_not_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            // #[ORM\\Column] private string $old;
            # #[ORM\\Column] private string $older;
            /* #[ORM\\Column]
               private string $oldest; */
        """)
        assert set(_columns(table)) == {"id"}

    def test_the_word_class_in_a_docblock_is_not_the_entity(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID, head="""\
            /**
             * This class keeps the things; see the `things` table.
             */
            #[ORM\\Entity]
            #[ORM\\Table(name: 'things')]""")
        assert table.class_name == "Thing"


class TestOtherAttributes:
    def test_attributes_grouped_in_one_bracket(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, """\
            #[ORM\\Id, ORM\\Column(type: 'integer')]
            private int $id;
        """)
        assert _columns(table)["id"].is_primary_key is True

    def test_a_foreign_attribute_and_a_trailing_id_around_the_column(self, tmp_path: Path) -> None:
        # The shape of big-crm's User: an API attribute carrying arrays before the column, the
        # column across lines with arrays of its own, and the key attribute — with parentheses —
        # after it; a validation attribute between a column and its property.
        table = _entity(tmp_path, """\
            #[ApiProperty(
                identifier: true,
                openapiContext: [
                    'type' => 'string',
                    'description' => 'The id'
                ]
            )]
            #[ORM\\Column(
                name: "id",
                type: "string",
                length: 36,
                nullable: false,
                options: ["fixed" => true, "collation" => "utf8_general_ci"]
            )]
            #[ORM\\Id()]
            private string $id;

            #[ORM\\Column(name: "user_name", type: "string", length: 60, nullable: true)]
            #[Assert\\Length(max: 60)]
            private ?string $userName;
        """)
        columns = _columns(table)
        assert columns["id"].is_primary_key is True
        assert columns["user_name"].is_nullable is True


class TestTypes:
    def test_a_union_typed_property_is_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(name: "is_admin", type: "boolean", nullable: true)]
            private string|bool|null $isAdmin = '0';
        """)
        assert _columns(table)["is_admin"].data_type == "boolean"

    def test_a_namespaced_nullable_type_is_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(nullable: true)]
            private ?\\DateTimeImmutable $dateEntered = null;
        """)
        column = _columns(table)["dateEntered"]
        assert (column.data_type, column.is_nullable) == ("timestamp", True)

    def test_a_type_given_by_a_dbal_constant(self, tmp_path: Path) -> None:
        # big-crm's FileRecord and TusUploadRecord write every type as `Types::NAME`.
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(type: Types::SMALLINT, nullable: true)]
            private ?int $orderNum = null;

            #[ORM\\Column(type: Types::DATETIME_IMMUTABLE, nullable: true)]
            private ?\\DateTimeImmutable $dateModified = null;

            #[ORM\\Column(type: Types::DATETIME_MUTABLE)]
            private \\DateTime $seenAt;
        """)
        columns = _columns(table)
        assert columns["orderNum"].data_type == "smallint"
        assert columns["dateModified"].data_type == "timestamp"
        assert columns["seenAt"].data_type == "timestamp"


class TestProperties:
    def test_a_promoted_constructor_parameter_is_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, """\
            public function __construct(
                #[ORM\\Id]
                #[ORM\\Column(type: 'integer')]
                private int $id,
                #[ORM\\Column(length: 80)]
                private string $title = '',
            ) {
            }
        """)
        columns = _columns(table)
        assert columns["id"].is_primary_key is True
        assert "title" in columns

    def test_a_static_property_is_not_a_column(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column]
            private static int $instances = 0;
        """)
        assert set(_columns(table)) == {"id"}

    def test_a_method_body_is_not_read_for_columns(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            public function rename(string $name): void
            {
                $template = '#[ORM\\Column] private string $ghost;';
                $this->name = $name;
            }
        """)
        assert set(_columns(table)) == {"id"}


class TestNamesAndKeys:
    def test_a_column_named_in_its_attribute_takes_that_name(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\Column(name: "user_hash", type: "string", length: 255, nullable: true)]
            private ?string $userHash;

            #[ORM\\Column('legacy_code')]
            private string $code;
        """)
        assert {"user_hash", "legacy_code"} <= set(_columns(table))
        assert "userHash" not in _columns(table)

    def test_a_composite_key_marks_every_one_of_its_columns(self, tmp_path: Path) -> None:
        # The shape of big-crm's MultiPhone: four key columns, none of them called `id`.
        table = _entity(tmp_path, """\
            #[ORM\\Id]
            #[ORM\\Column(type: 'string', length: 20)]
            private string $parentType;

            #[ORM\\Id]
            #[ORM\\Column(type: 'string', length: 36)]
            private string $parentId;

            #[ORM\\Id]
            #[ORM\\Column(type: 'integer', options: ['unsigned' => true])]
            private int $orderNum;

            #[ORM\\Column(type: 'string', length: 13)]
            private string $phone;
        """)
        keys = {c.name for c in table.columns if c.is_primary_key}
        assert keys == {"parentType", "parentId", "orderNum"}

    def test_the_key_is_where_the_id_attribute_stands_not_a_column_called_id(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, """\
            #[ORM\\Id]
            #[ORM\\Column(type: 'guid')]
            private string $uuid;

            #[ORM\\Column(type: 'integer')]
            private int $id;
        """)
        columns = _columns(table)
        assert (columns["uuid"].is_primary_key, columns["id"].is_primary_key) == (True, False)

    def test_a_table_named_positionally_or_after_another_argument(self, tmp_path: Path) -> None:
        positional = _write(tmp_path, "a/A.php", """\
            <?php
            namespace App;
            use Doctrine\\ORM\\Mapping as ORM;
            #[ORM\\Entity(repositoryClass: ARepository::class)]
            #[ORM\\Table('legacy_a')]
            class A { #[ORM\\Id] #[ORM\\Column] private int $id; }
        """)
        named_later = _write(tmp_path, "b/B.php", """\
            <?php
            namespace App;
            use Doctrine\\ORM\\Mapping as ORM;
            #[ORM\\Entity]
            #[ORM\\Table(schema: 'crm', name: 'accounts')]
            class B { #[ORM\\Id] #[ORM\\Column] private int $id; }
        """)
        assert set(_tables(tmp_path, positional, named_later)) == {"legacy_a", "accounts"}


class TestRelations:
    def test_a_to_one_relation_without_target_entity_takes_the_property_type(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\ManyToOne(inversedBy: 'orders')]
            private ?Customer $buyer = null;
        """)
        assert table.foreign_keys == [("buyer_id", "customer", "id")]

    def test_a_join_column_names_the_foreign_key(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\ManyToOne(targetEntity: User::class)]
            #[ORM\\JoinColumn(name: 'owner_ref', referencedColumnName: 'uid', nullable: false)]
            private User $owner;

            #[ORM\\OneToOne(targetEntity: 'App\\Entity\\Profile')]
            private Profile $profile;
        """)
        assert table.foreign_keys == [("owner_ref", "user", "uid"), ("profile_id", "profile", "id")]

    def test_a_to_many_relation_is_not_a_foreign_key_here(self, tmp_path: Path) -> None:
        table = _entity(tmp_path, ID + """\
            #[ORM\\OneToMany(mappedBy: 'thing', targetEntity: Line::class)]
            private Collection $lines;
        """)
        assert (table.foreign_keys, set(_columns(table))) == ([], {"id"})
