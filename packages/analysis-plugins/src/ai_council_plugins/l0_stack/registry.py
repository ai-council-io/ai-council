"""Technology detector registry — declarative rules for stack detection.

Each ``TechDetector`` entry describes how to detect a specific technology
by inspecting config files and file-system markers.  Adding support for
a new framework = appending one entry to ``DETECTORS``.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ConfigFileRule:
    """Rule for detecting a technology in a config/manifest file.

    Attributes:
        file: Config file name (e.g. "package.json", "pyproject.toml")
            or glob (e.g. "*.csproj"). Matched against every file in the
            repository tree (gitignore-respected), shallowest-first — so
            monorepo workspace members are covered, not just the root.
        section: Dot-path to the dependency section
            (e.g. "dependencies", "project.dependencies").
            For flat files like requirements.txt use ``None``.
        key: Package name to look for within the section
            (e.g. "react", "django").  Matched case-insensitively.
            For flat files this is matched against parsed dep names.
        package_declaration: Match the section's own name and version.
    """

    file: str
    section: str | None
    key: str
    package_declaration: bool = False


@dataclass(frozen=True)
class TechDetector:
    """Declarative descriptor for a single technology.

    Attributes:
        name: Machine name (e.g. "react", "django").
        display_name: Human-readable name (e.g. "React", "Django").
        category: One of the predefined technology categories.
        config_rules: Rules matched against parsed config files.
        file_patterns: Glob patterns for marker files
            (e.g. "manage.py", "angular.json").
    """

    name: str
    display_name: str
    category: str
    config_rules: list[ConfigFileRule] = field(default_factory=list)
    file_patterns: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helper shortcuts
# ---------------------------------------------------------------------------

def _pypi(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a PyPI package in common Python manifest files."""
    normalized = key.lower().replace("-", "_")
    return [
        ConfigFileRule("pyproject.toml", "project.dependencies", normalized),
        ConfigFileRule("pyproject.toml", "tool.poetry.dependencies", key),
        ConfigFileRule("pyproject.toml", "tool.uv.dev-dependencies", normalized),
        ConfigFileRule("pyproject.toml", "dependency-groups.dev", normalized),
        ConfigFileRule("requirements.txt", None, normalized),
        ConfigFileRule("setup.cfg", "options.install_requires", normalized),
    ]


def _npm(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect an npm package in package.json."""
    return [
        ConfigFileRule("package.json", "dependencies", key),
        ConfigFileRule("package.json", "devDependencies", key),
    ]


def _composer(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a Composer package in composer.json."""
    return [
        ConfigFileRule("composer.json", "require", key),
        ConfigFileRule("composer.json", "require-dev", key),
    ]


def _maven(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a Maven/Gradle dependency by artifact fragment."""
    return [
        ConfigFileRule("pom.xml", None, key),
        ConfigFileRule("build.gradle", None, key),
        ConfigFileRule("build.gradle.kts", None, key),
    ]


def _cargo(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a Cargo crate in Cargo.toml."""
    return [
        ConfigFileRule("Cargo.toml", "package", key, package_declaration=True),
        ConfigFileRule("Cargo.toml", "dependencies", key),
    ]


def _gem(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a Ruby gem in Gemfile."""
    return [ConfigFileRule("Gemfile", None, key)]


def _nuget(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a NuGet package referenced in *.csproj files.

    ``*.csproj`` is a glob (project-specific name); the engine text-searches
    every matching file for ``<PackageReference Include="key" .../>``.
    """
    return [
        ConfigFileRule("*.csproj", None, key),
    ]


def _cmake(key: str) -> list[ConfigFileRule]:
    """Shortcut: detect a C/C++ dependency in CMake / Conan / vcpkg manifests."""
    return [
        ConfigFileRule("CMakeLists.txt", None, key),
        ConfigFileRule("conanfile.txt", None, key),
        ConfigFileRule("conanfile.py", None, key),
        ConfigFileRule("vcpkg.json", None, key),
    ]


# ===========================================================================
# DETECTORS — the full registry
# ===========================================================================

DETECTORS: list[TechDetector] = [
    # -------------------------------------------------------------------
    # Backend Frameworks — Python
    # -------------------------------------------------------------------
    TechDetector(
        name="django",
        display_name="Django",
        category="backend_framework",
        config_rules=_pypi("django"),
        file_patterns=["manage.py", "*/settings.py"],
    ),
    TechDetector(
        name="fastapi",
        display_name="FastAPI",
        category="backend_framework",
        config_rules=_pypi("fastapi"),
    ),
    TechDetector(
        name="flask",
        display_name="Flask",
        category="backend_framework",
        config_rules=_pypi("flask"),
    ),
    TechDetector(
        name="starlette",
        display_name="Starlette",
        category="backend_framework",
        config_rules=_pypi("starlette"),
    ),
    TechDetector(
        name="celery",
        display_name="Celery",
        category="backend_framework",
        config_rules=_pypi("celery"),
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — PHP
    # -------------------------------------------------------------------
    TechDetector(
        name="laravel",
        display_name="Laravel",
        category="backend_framework",
        config_rules=_composer("laravel/framework"),
        file_patterns=["artisan"],
    ),
    TechDetector(
        name="symfony",
        display_name="Symfony",
        category="backend_framework",
        config_rules=_composer("symfony/framework-bundle"),
        file_patterns=["bin/console", "symfony.lock"],
    ),
    TechDetector(
        name="yii2",
        display_name="Yii 2",
        category="backend_framework",
        config_rules=_composer("yiisoft/yii2"),
        file_patterns=["yii"],
    ),
    TechDetector(
        name="codeigniter",
        display_name="CodeIgniter",
        category="backend_framework",
        config_rules=_composer("codeigniter4/framework"),
        file_patterns=["spark"],
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — JavaScript / TypeScript
    # -------------------------------------------------------------------
    TechDetector(
        name="express",
        display_name="Express",
        category="backend_framework",
        config_rules=_npm("express"),
    ),
    TechDetector(
        name="nestjs",
        display_name="NestJS",
        category="backend_framework",
        config_rules=_npm("@nestjs/core"),
        file_patterns=["nest-cli.json"],
    ),
    TechDetector(
        name="koa",
        display_name="Koa",
        category="backend_framework",
        config_rules=_npm("koa"),
    ),
    TechDetector(
        name="fastify",
        display_name="Fastify",
        category="backend_framework",
        config_rules=_npm("fastify"),
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — Java / Kotlin
    # -------------------------------------------------------------------
    TechDetector(
        name="spring_boot",
        display_name="Spring Boot",
        category="backend_framework",
        config_rules=_maven("spring-boot"),
        file_patterns=["src/main/resources/application.properties", "src/main/resources/application.yml"],
    ),
    TechDetector(
        name="quarkus",
        display_name="Quarkus",
        category="backend_framework",
        config_rules=_maven("quarkus"),
    ),
    TechDetector(
        name="spring_web",
        display_name="Spring Web MVC",
        category="backend_framework",
        config_rules=_maven("spring-boot-starter-web") + _maven("spring-webmvc"),
    ),
    TechDetector(
        name="spring_webflux",
        display_name="Spring WebFlux",
        category="backend_framework",
        config_rules=_maven("spring-boot-starter-webflux") + _maven("spring-webflux"),
    ),
    TechDetector(
        name="micronaut",
        display_name="Micronaut",
        category="backend_framework",
        config_rules=_maven("micronaut"),
    ),
    TechDetector(
        name="ktor",
        display_name="Ktor",
        category="backend_framework",
        config_rules=_maven("ktor-server"),
    ),
    TechDetector(
        name="jax_rs",
        display_name="JAX-RS (Jersey)",
        category="backend_framework",
        config_rules=_maven("jersey-server") + _maven("jax-rs"),
    ),
    TechDetector(
        name="vertx",
        display_name="Vert.x",
        category="backend_framework",
        config_rules=_maven("vertx-core"),
    ),

    # -------------------------------------------------------------------
    # ORMs — Java / Kotlin (JVM)
    # -------------------------------------------------------------------
    TechDetector(
        name="spring_data_jpa",
        display_name="Spring Data JPA",
        category="orm",
        config_rules=_maven("spring-boot-starter-data-jpa") + _maven("spring-data-jpa"),
    ),
    TechDetector(
        name="hibernate",
        display_name="Hibernate",
        category="orm",
        config_rules=_maven("hibernate-core") + _maven("hibernate-entitymanager"),
    ),
    TechDetector(
        name="jpa",
        display_name="JPA",
        category="orm",
        config_rules=_maven("jakarta.persistence") + _maven("javax.persistence"),
    ),
    TechDetector(
        name="mybatis",
        display_name="MyBatis",
        category="orm",
        config_rules=_maven("mybatis"),
    ),
    TechDetector(
        name="jooq",
        display_name="jOOQ",
        category="orm",
        config_rules=_maven("jooq"),
    ),
    TechDetector(
        name="exposed",
        display_name="Exposed",
        category="orm",
        config_rules=_maven("exposed-core"),
    ),
    # Build tools Maven / Gradle are registered once in the shared build_tool
    # section below (they also cover JS/other JVM projects).

    # -------------------------------------------------------------------
    # Backend Frameworks — Ruby
    # -------------------------------------------------------------------
    TechDetector(
        name="rails",
        display_name="Ruby on Rails",
        category="backend_framework",
        config_rules=_gem("rails"),
        file_patterns=["bin/rails", "config/routes.rb"],
    ),
    TechDetector(
        name="sinatra",
        display_name="Sinatra",
        category="backend_framework",
        config_rules=_gem("sinatra"),
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — Rust
    # -------------------------------------------------------------------
    TechDetector(
        name="actix_web",
        display_name="Actix Web",
        category="backend_framework",
        config_rules=_cargo("actix-web"),
    ),
    TechDetector(
        name="axum",
        display_name="Axum",
        category="backend_framework",
        config_rules=_cargo("axum"),
    ),
    TechDetector(
        name="rocket",
        display_name="Rocket",
        category="backend_framework",
        config_rules=_cargo("rocket"),
    ),
    TechDetector(
        name="warp",
        display_name="Warp",
        category="backend_framework",
        config_rules=_cargo("warp"),
    ),
    TechDetector(
        name="tonic",
        display_name="tonic (gRPC)",
        category="backend_framework",
        config_rules=_cargo("tonic"),
    ),
    TechDetector(
        name="tokio",
        display_name="Tokio",
        category="library",
        config_rules=_cargo("tokio"),
    ),

    # -------------------------------------------------------------------
    # ORMs — Rust (sqlx has no models: its tables come from .sql migrations)
    # -------------------------------------------------------------------
    TechDetector(
        name="diesel",
        display_name="Diesel",
        category="orm",
        config_rules=_cargo("diesel"),
    ),
    TechDetector(
        name="sea_orm",
        display_name="SeaORM",
        category="orm",
        config_rules=_cargo("sea-orm"),
    ),
    TechDetector(
        name="sqlx",
        display_name="SQLx",
        category="orm",
        config_rules=_cargo("sqlx"),
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — Go (file-pattern only, no manifest deps)
    # -------------------------------------------------------------------
    TechDetector(
        name="gin",
        display_name="Gin",
        category="backend_framework",
        file_patterns=["go.sum"],
        config_rules=[ConfigFileRule("go.mod", None, "github.com/gin-gonic/gin")],
    ),

    # -------------------------------------------------------------------
    # Backend Frameworks — .NET
    # -------------------------------------------------------------------
    TechDetector(
        name="aspnet_core",
        display_name="ASP.NET Core",
        category="backend_framework",
        config_rules=_nuget("Microsoft.AspNetCore"),
        file_patterns=["*.csproj", "Program.cs", "Startup.cs"],
    ),
    TechDetector(
        name="dotnet",
        display_name=".NET",
        category="platform",
        file_patterns=["*.csproj", "*.sln", "*.fsproj", "global.json"],
    ),

    # -------------------------------------------------------------------
    # ORMs — .NET
    # -------------------------------------------------------------------
    TechDetector(
        name="entity_framework_core",
        display_name="Entity Framework Core",
        category="orm",
        config_rules=_nuget("Microsoft.EntityFrameworkCore"),
    ),
    TechDetector(
        name="entity_framework",
        display_name="Entity Framework",
        category="orm",
        config_rules=_nuget("EntityFramework"),
    ),
    TechDetector(
        name="dapper",
        display_name="Dapper",
        category="orm",
        config_rules=_nuget("Dapper"),
    ),

    # -------------------------------------------------------------------
    # Build systems / package managers — C / C++
    # -------------------------------------------------------------------
    TechDetector(
        name="cmake",
        display_name="CMake",
        category="build_tool",
        file_patterns=["CMakeLists.txt", "*.cmake"],
    ),
    TechDetector(
        name="make",
        display_name="Make",
        category="build_tool",
        file_patterns=["Makefile", "makefile", "GNUmakefile"],
    ),
    TechDetector(
        name="conan",
        display_name="Conan",
        category="build_tool",
        file_patterns=["conanfile.txt", "conanfile.py"],
    ),
    TechDetector(
        name="vcpkg",
        display_name="vcpkg",
        category="build_tool",
        file_patterns=["vcpkg.json"],
    ),

    # -------------------------------------------------------------------
    # Libraries — C / C++
    # -------------------------------------------------------------------
    TechDetector(
        name="boost",
        display_name="Boost",
        category="library",
        config_rules=_cmake("Boost") + _cmake("boost"),
    ),
    TechDetector(
        name="qt",
        display_name="Qt",
        category="library",
        config_rules=_cmake("Qt5") + _cmake("Qt6") + _cmake("Qt"),
        file_patterns=["*.pro", "*.qrc"],
    ),

    # -------------------------------------------------------------------
    # Frontend Frameworks
    # -------------------------------------------------------------------
    TechDetector(
        name="react",
        display_name="React",
        category="frontend_framework",
        config_rules=_npm("react"),
    ),
    TechDetector(
        name="vue",
        display_name="Vue.js",
        category="frontend_framework",
        config_rules=_npm("vue"),
    ),
    TechDetector(
        name="angular",
        display_name="Angular",
        category="frontend_framework",
        config_rules=_npm("@angular/core"),
        file_patterns=["angular.json"],
    ),
    TechDetector(
        name="svelte",
        display_name="Svelte",
        category="frontend_framework",
        config_rules=_npm("svelte"),
        file_patterns=["svelte.config.js", "svelte.config.ts"],
    ),
    TechDetector(
        name="nextjs",
        display_name="Next.js",
        category="frontend_framework",
        config_rules=_npm("next"),
        file_patterns=["next.config.js", "next.config.mjs", "next.config.ts"],
    ),
    TechDetector(
        name="nuxt",
        display_name="Nuxt",
        category="frontend_framework",
        config_rules=_npm("nuxt"),
        file_patterns=["nuxt.config.js", "nuxt.config.ts"],
    ),
    TechDetector(
        name="remix",
        display_name="Remix",
        category="frontend_framework",
        config_rules=_npm("@remix-run/react"),
    ),
    TechDetector(
        name="astro",
        display_name="Astro",
        category="frontend_framework",
        config_rules=_npm("astro"),
        file_patterns=["astro.config.mjs", "astro.config.ts"],
    ),

    # -------------------------------------------------------------------
    # Platforms (CMS, CRM, e-commerce, etc.)
    # -------------------------------------------------------------------
    TechDetector(
        name="suitecrm",
        display_name="SuiteCRM",
        category="platform",
        config_rules=_composer("suitecrm/suitecrm"),
        file_patterns=[
            "suitecrm.php",
            # Core SuiteCRM/SugarCRM MVC structure.
            "modules/Accounts/Account.php",
            "include/MVC/Controller/",
            # Extension Framework — hallmark of SuiteCRM customizations.
            "custom/Extension/",
        ],
    ),
    TechDetector(
        name="sugarcrm",
        display_name="SugarCRM",
        category="platform",
        file_patterns=["sugar_version.php"],
    ),
    TechDetector(
        name="odoo",
        display_name="Odoo",
        category="platform",
        file_patterns=["odoo-bin", "__manifest__.py", "odoo/addons/"],
        config_rules=_pypi("odoo"),
    ),
    TechDetector(
        name="erpnext",
        display_name="ERPNext",
        category="platform",
        config_rules=_pypi("erpnext"),
        file_patterns=["sites/common_site_config.json"],
    ),
    TechDetector(
        name="wordpress",
        display_name="WordPress",
        category="platform",
        file_patterns=["wp-config.php", "wp-content/"],
    ),
    TechDetector(
        name="drupal",
        display_name="Drupal",
        category="platform",
        config_rules=_composer("drupal/core"),
        file_patterns=["sites/default/settings.php"],
    ),
    TechDetector(
        name="magento",
        display_name="Magento",
        category="platform",
        config_rules=_composer("magento/product-community-edition"),
        file_patterns=["bin/magento"],
    ),
    TechDetector(
        name="prestashop",
        display_name="PrestaShop",
        category="platform",
        config_rules=_composer("prestashop/prestashop"),
        file_patterns=["config/defines.inc.php", "classes/Shop.php"],
    ),
    TechDetector(
        name="shopify",
        display_name="Shopify (Theme/App)",
        category="platform",
        config_rules=_npm("@shopify/cli"),
        file_patterns=["shopify.app.toml"],
    ),
    TechDetector(
        name="strapi",
        display_name="Strapi",
        category="platform",
        config_rules=_npm("@strapi/strapi"),
    ),
    TechDetector(
        name="medusa",
        display_name="Medusa",
        category="platform",
        config_rules=_npm("@medusajs/medusa"),
        file_patterns=["medusa-config.js", "medusa-config.ts"],
    ),
    TechDetector(
        name="saleor",
        display_name="Saleor",
        category="platform",
        config_rules=_pypi("saleor"),
    ),

    # -------------------------------------------------------------------
    # ORMs & Database Libraries
    # -------------------------------------------------------------------
    TechDetector(
        name="sqlalchemy",
        display_name="SQLAlchemy",
        category="orm",
        config_rules=_pypi("sqlalchemy"),
    ),
    TechDetector(
        name="django_orm",
        display_name="Django ORM",
        category="orm",
        config_rules=_pypi("django"),
    ),
    TechDetector(
        name="tortoise_orm",
        display_name="Tortoise ORM",
        category="orm",
        config_rules=_pypi("tortoise-orm"),
    ),
    TechDetector(
        name="eloquent",
        display_name="Eloquent",
        category="orm",
        config_rules=_composer("illuminate/database"),
    ),
    TechDetector(
        name="doctrine",
        display_name="Doctrine",
        category="orm",
        config_rules=_composer("doctrine/orm"),
    ),
    TechDetector(
        name="prisma",
        display_name="Prisma",
        category="orm",
        config_rules=_npm("prisma"),
        file_patterns=["prisma/schema.prisma"],
    ),
    TechDetector(
        name="typeorm",
        display_name="TypeORM",
        category="orm",
        config_rules=_npm("typeorm"),
    ),
    TechDetector(
        name="sequelize",
        display_name="Sequelize",
        category="orm",
        config_rules=_npm("sequelize"),
    ),
    TechDetector(
        name="active_record",
        display_name="Active Record",
        category="orm",
        config_rules=_gem("activerecord"),
    ),

    # -------------------------------------------------------------------
    # Databases (detected via client libraries or config)
    # -------------------------------------------------------------------
    TechDetector(
        name="postgresql",
        display_name="PostgreSQL",
        category="database",
        config_rules=[
            *_pypi("psycopg2"),
            *_pypi("asyncpg"),
            *_npm("pg"),
            *_composer("ext-pgsql"),
            *_gem("pg"),
        ],
    ),
    TechDetector(
        name="mysql",
        display_name="MySQL",
        category="database",
        config_rules=[
            *_pypi("mysqlclient"),
            *_pypi("pymysql"),
            *_npm("mysql2"),
            *_composer("ext-mysqli"),
            *_gem("mysql2"),
        ],
    ),
    TechDetector(
        name="mongodb",
        display_name="MongoDB",
        category="database",
        config_rules=[
            *_pypi("pymongo"),
            *_pypi("motor"),
            *_npm("mongodb"),
            *_npm("mongoose"),
        ],
    ),
    TechDetector(
        name="redis",
        display_name="Redis",
        category="database",
        config_rules=[
            *_pypi("redis"),
            *_npm("redis"),
            *_npm("ioredis"),
            *_composer("predis/predis"),
        ],
    ),
    TechDetector(
        name="elasticsearch",
        display_name="Elasticsearch",
        category="database",
        config_rules=[
            *_pypi("elasticsearch"),
            *_npm("@elastic/elasticsearch"),
        ],
    ),
    TechDetector(
        name="sqlite",
        display_name="SQLite",
        category="database",
        config_rules=[
            *_npm("better-sqlite3"),
            *_pypi("aiosqlite"),
        ],
    ),

    # -------------------------------------------------------------------
    # Testing Frameworks
    # -------------------------------------------------------------------
    TechDetector(
        name="pytest",
        display_name="pytest",
        category="testing",
        config_rules=_pypi("pytest"),
        file_patterns=["pytest.ini", "conftest.py"],
    ),
    TechDetector(
        name="jest",
        display_name="Jest",
        category="testing",
        config_rules=_npm("jest"),
        file_patterns=["jest.config.js", "jest.config.ts"],
    ),
    TechDetector(
        name="vitest",
        display_name="Vitest",
        category="testing",
        config_rules=_npm("vitest"),
        file_patterns=["vitest.config.ts", "vitest.config.js"],
    ),
    TechDetector(
        name="phpunit",
        display_name="PHPUnit",
        category="testing",
        config_rules=_composer("phpunit/phpunit"),
        file_patterns=["phpunit.xml", "phpunit.xml.dist"],
    ),
    TechDetector(
        name="rspec",
        display_name="RSpec",
        category="testing",
        config_rules=_gem("rspec"),
        file_patterns=[".rspec"],
    ),
    TechDetector(
        name="playwright",
        display_name="Playwright",
        category="testing",
        config_rules=[*_npm("@playwright/test"), *_pypi("playwright")],
        file_patterns=["playwright.config.ts", "playwright.config.js"],
    ),
    TechDetector(
        name="cypress",
        display_name="Cypress",
        category="testing",
        config_rules=_npm("cypress"),
        file_patterns=["cypress.config.js", "cypress.config.ts"],
    ),

    # -------------------------------------------------------------------
    # Build Tools & Bundlers
    # -------------------------------------------------------------------
    TechDetector(
        name="webpack",
        display_name="Webpack",
        category="build_tool",
        config_rules=_npm("webpack"),
        file_patterns=["webpack.config.js", "webpack.config.ts"],
    ),
    TechDetector(
        name="vite",
        display_name="Vite",
        category="build_tool",
        config_rules=_npm("vite"),
        file_patterns=["vite.config.js", "vite.config.ts"],
    ),
    TechDetector(
        name="esbuild",
        display_name="esbuild",
        category="build_tool",
        config_rules=_npm("esbuild"),
    ),
    TechDetector(
        name="turbopack",
        display_name="Turbopack",
        category="build_tool",
        config_rules=_npm("@vercel/turbopack-ecmascript"),
    ),
    TechDetector(
        name="gradle",
        display_name="Gradle",
        category="build_tool",
        file_patterns=["build.gradle", "build.gradle.kts", "gradlew"],
    ),
    TechDetector(
        name="maven",
        display_name="Maven",
        category="build_tool",
        file_patterns=["pom.xml", "mvnw"],
    ),
    TechDetector(
        name="cargo",
        display_name="Cargo",
        category="build_tool",
        file_patterns=["Cargo.toml"],
    ),

    # -------------------------------------------------------------------
    # CI/CD
    # -------------------------------------------------------------------
    TechDetector(
        name="github_actions",
        display_name="GitHub Actions",
        category="ci_cd",
        file_patterns=[".github/workflows/*.yml", ".github/workflows/*.yaml"],
    ),
    TechDetector(
        name="gitlab_ci",
        display_name="GitLab CI",
        category="ci_cd",
        file_patterns=[".gitlab-ci.yml"],
    ),
    TechDetector(
        name="jenkins",
        display_name="Jenkins",
        category="ci_cd",
        file_patterns=["Jenkinsfile"],
    ),

    # -------------------------------------------------------------------
    # Runtime / Infrastructure
    # -------------------------------------------------------------------
    TechDetector(
        name="docker",
        display_name="Docker",
        category="runtime",
        file_patterns=["Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml"],
    ),
    TechDetector(
        name="kubernetes",
        display_name="Kubernetes",
        category="runtime",
        file_patterns=["k8s/", "kubernetes/", "helm/"],
    ),
    TechDetector(
        name="terraform",
        display_name="Terraform",
        category="runtime",
        file_patterns=["*.tf", "terraform.tfvars"],
    ),
    TechDetector(
        name="temporal",
        display_name="Temporal",
        category="runtime",
        config_rules=[*_pypi("temporalio"), *_npm("@temporalio/client")],
    ),
    TechDetector(
        name="nats",
        display_name="NATS",
        category="runtime",
        config_rules=[*_pypi("nats-py"), *_npm("nats")],
    ),

    # -------------------------------------------------------------------
    # Libraries (notable, commonly shapes project patterns)
    # -------------------------------------------------------------------
    TechDetector(
        name="graphql",
        display_name="GraphQL",
        category="library",
        config_rules=[
            *_pypi("graphene"),
            *_pypi("strawberry-graphql"),
            *_npm("graphql"),
            *_npm("@apollo/server"),
        ],
    ),
    TechDetector(
        name="grpc",
        display_name="gRPC",
        category="library",
        config_rules=[
            *_pypi("grpcio"),
            *_pypi("betterproto"),
            *_npm("@grpc/grpc-js"),
        ],
        file_patterns=["*.proto"],
    ),
    TechDetector(
        name="tailwindcss",
        display_name="Tailwind CSS",
        category="library",
        config_rules=_npm("tailwindcss"),
        file_patterns=["tailwind.config.js", "tailwind.config.ts"],
    ),
]

# Build a name→detector lookup for convenience.
DETECTOR_BY_NAME: dict[str, TechDetector] = {d.name: d for d in DETECTORS}
