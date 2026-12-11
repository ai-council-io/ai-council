"""Unit tests for Data Layer PHP ORM parser."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.data_layer.php_orm import parse_php_orm_files


@pytest.fixture()
def tmp_project(tmp_path: Path) -> Path:
    return tmp_path


def _write_file(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestEloquentParsing:
    def test_basic_eloquent_model(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "User.php", """\
            <?php
            namespace App\\Models;

            use Illuminate\\Database\\Eloquent\\Model;

            class User extends Model
            {
                protected $table = 'users';
                protected $fillable = ['name', 'email'];
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "eloquent"
        col_names = {c.name for c in t.columns}
        assert "id" in col_names  # auto-added
        assert "name" in col_names
        assert "email" in col_names

    def test_eloquent_auto_table_name(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "BlogPost.php", """\
            <?php
            namespace App\\Models;

            use Illuminate\\Database\\Eloquent\\Model;

            class BlogPost extends Model
            {
                protected $fillable = ['title', 'body'];
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        assert tables[0].name == "blog_posts"

    def test_eloquent_casts(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "Product.php", """\
            <?php
            namespace App\\Models;

            use Illuminate\\Database\\Eloquent\\Model;

            class Product extends Model
            {
                protected $table = 'products';
                protected $fillable = ['name', 'price', 'active'];
                protected $casts = [
                    'price' => 'float',
                    'active' => 'boolean',
                ];
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        cols = {c.name: c for c in tables[0].columns}
        assert cols["price"].data_type == "float"
        assert cols["active"].data_type == "boolean"

    def test_belongs_to_is_read_inside_its_own_method(self, tmp_project: Path) -> None:
        # Measured 2026-10-30: the relation was matched from the FIRST `public function` lazily on
        # to a `belongsTo` anywhere after it, so a `hasMany` method ahead of it named the key.
        f = _write_file(tmp_project, "Post.php", """\
            <?php
            namespace App\\Models;

            use Illuminate\\Database\\Eloquent\\Model;

            class Post extends Model
            {
                protected $fillable = ['title'];

                public function comments()
                {
                    return $this->hasMany(Comment::class);
                }

                public function author()
                {
                    return $this->belongsTo(User::class);
                }
            }
        """)
        post = parse_php_orm_files([f], tmp_project, "test")[0]
        assert post.foreign_keys == [("author_id", "users", "id")]
        assert "comments_id" not in {c.name for c in post.columns}

    def test_comments_do_not_shape_the_model(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "Post.php", """\
            <?php
            namespace App\\Models;

            use Illuminate\\Database\\Eloquent\\Model;

            // class LegacyPost extends Model — replaced by Post below.
            class Post extends Model
            {
                protected $table = 'posts';
                protected $fillable = ['title', /* see [the docs] */ 'body'];
            }
        """)
        post = parse_php_orm_files([f], tmp_project, "test")[0]
        assert post.class_name == "Post"
        assert {"title", "body"} <= {c.name for c in post.columns}


class TestDoctrineParsing:
    def test_basic_doctrine_entity(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "User.php", """\
            <?php
            namespace App\\Entity;

            use Doctrine\\ORM\\Mapping as ORM;

            #[ORM\\Entity]
            #[ORM\\Table(name: 'users')]
            class User
            {
                #[ORM\\Id]
                #[ORM\\Column(type: 'integer')]
                private int $id;

                #[ORM\\Column(type: 'string')]
                private string $name;

                #[ORM\\Column(type: 'string')]
                private string $email;
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "doctrine"
        cols = {c.name: c for c in t.columns}
        assert cols["id"].is_primary_key is True
        assert cols["name"].data_type == "varchar"

    def test_doctrine_foreign_key(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "Order.php", """\
            <?php
            namespace App\\Entity;

            use Doctrine\\ORM\\Mapping as ORM;

            #[ORM\\Entity]
            #[ORM\\Table(name: 'orders')]
            class Order
            {
                #[ORM\\Id]
                #[ORM\\Column(type: 'integer')]
                private int $id;

                #[ORM\\ManyToOne(targetEntity: User::class)]
                private User $user;
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        order = tables[0]
        assert len(order.foreign_keys) == 1
        fk = order.foreign_keys[0]
        assert fk[1] == "user"  # ref table (snake_case of User)
        assert fk[2] == "id"

    def test_doctrine_auto_table_name(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "BlogPost.php", """\
            <?php
            namespace App\\Entity;

            use Doctrine\\ORM\\Mapping as ORM;

            #[ORM\\Entity]
            class BlogPost
            {
                #[ORM\\Id]
                #[ORM\\Column(type: 'integer')]
                private int $id;
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        assert tables[0].name == "blog_post"

    def test_skips_non_entity(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "Service.php", """\
            <?php
            namespace App\\Service;

            class UserService
            {
                public function findUser(int $id): array
                {
                    return [];
                }
            }
        """)
        tables = parse_php_orm_files([f], tmp_project, "test")
        assert len(tables) == 0
