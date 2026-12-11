"""Unit tests for Data Layer C# (Entity Framework Core) ORM parser."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.data_layer.csharp_orm import parse_csharp_orm_files


@pytest.fixture()
def tmp_project(tmp_path: Path) -> Path:
    return tmp_path


def _write(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestEntityFramework:
    def test_dbset_entity(self, tmp_project: Path) -> None:
        ctx = _write(tmp_project, "AppContext.cs", """\
            using Microsoft.EntityFrameworkCore;
            namespace App.Data;
            public class AppDbContext : DbContext
            {
                public DbSet<User> Users { get; set; }
            }
        """)
        user = _write(tmp_project, "User.cs", """\
            namespace App.Models;
            public class User
            {
                public int Id { get; set; }
                public string Name { get; set; }
                public string Email { get; set; }
            }
        """)
        tables = parse_csharp_orm_files([ctx, user], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "Users"  # DbSet property name
        assert t.class_name == "User"
        assert t.orm == "entityframework"
        cols = {c.name: c for c in t.columns}
        assert {"Id", "Name", "Email"} <= set(cols)
        assert cols["Id"].is_primary_key is True
        assert cols["Name"].data_type == "varchar"
        assert t.class_fqn == "test::csharp_class/App.Models.User"

    def test_table_attribute(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Product.cs", """\
            using System.ComponentModel.DataAnnotations;
            using System.ComponentModel.DataAnnotations.Schema;
            namespace App.Models;
            [Table("products")]
            public class Product
            {
                [Key]
                public int ProductId { get; set; }
                public decimal Price { get; set; }
                public bool InStock { get; set; }
            }
        """)
        tables = parse_csharp_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "products"
        cols = {c.name: c for c in t.columns}
        assert cols["ProductId"].is_primary_key is True
        assert cols["Price"].data_type == "numeric"
        assert cols["InStock"].data_type == "boolean"

    def test_foreign_key_convention(self, tmp_project: Path) -> None:
        ctx = _write(tmp_project, "Ctx.cs", """\
            using Microsoft.EntityFrameworkCore;
            namespace App.Data;
            public class Ctx : DbContext
            {
                public DbSet<Order> Orders { get; set; }
                public DbSet<Customer> Customers { get; set; }
            }
        """)
        order = _write(tmp_project, "Order.cs", """\
            namespace App.Models;
            public class Order
            {
                public int Id { get; set; }
                public int CustomerId { get; set; }
            }
        """)
        customer = _write(tmp_project, "Customer.cs", """\
            namespace App.Models;
            public class Customer
            {
                public int Id { get; set; }
                public string Name { get; set; }
            }
        """)
        tables = parse_csharp_orm_files([ctx, order, customer], tmp_project, "test", {})
        order_t = next(t for t in tables if t.class_name == "Order")
        assert ("CustomerId", "Customers", "Id") in order_t.foreign_keys

    def test_navigation_property_skipped(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Blog.cs", """\
            namespace App.Models;
            [Table("blogs")]
            public class Blog
            {
                [Key]
                public int Id { get; set; }
                public string Title { get; set; }
                public ICollection<Post> Posts { get; set; }
            }
        """)
        tables = parse_csharp_orm_files([f], tmp_project, "test", {})
        col_names = {c.name for c in tables[0].columns}
        assert "Posts" not in col_names
        assert {"Id", "Title"} <= col_names

    def test_non_entity_ignored(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Helper.cs", """\
            namespace App.Util;
            public class Helper
            {
                public int Compute() { return 1; }
            }
        """)
        tables = parse_csharp_orm_files([f], tmp_project, "test", {})
        assert tables == []
