"""`docker-compose.images.yml` runs every image of this project from a registry, and builds none.

The overlay is a list, so it is gated: the population is derived from `docker-compose.yml`
itself — every service it builds (`build:`) or runs from an image of this project
(`image: ai-council/...`, e.g. temporal-server, which a script builds) — and the overlay must
name exactly those services. A service added to the stack later and forgotten here would be
built from source on a pull-only install, or fail to start, with nothing in the deploy saying why.

Each entry must:
* name its image `${AI_COUNCIL_IMAGE_REGISTRY}/<name>:${AI_COUNCIL_IMAGE_TAG}`, where <name> is
  the base file's own `ai-council/<name>` or, for a service built from source, the service's
  name — so one image behind several services (pg-migrator) is pulled once;
* take `build:` away with `!reset` — with `build:` beside `image:`, `compose up` builds from
  source whenever the pull fails, and says nothing (measured, compose v2.32.4, 2026-12-01);
* pull only what is missing — the base file's `pull_policy: build` would otherwise survive the
  merge and ask compose to build a service that no longer has a `build:`.
"""

from __future__ import annotations

from pathlib import Path

from tests.compose_yaml import load_compose, reset_keys

_INFRA = Path(__file__).resolve().parents[3] / "infrastructure"
_BASE = _INFRA / "docker-compose.yml"
_OVERLAY = _INFRA / "docker-compose.images.yml"
_OWN_IMAGE = "ai-council/"


def images_this_project_makes(base: dict) -> dict[str, str]:
    """service -> the short image name the overlay must pull for it."""
    expected: dict[str, str] = {}
    for name, service in (base.get("services") or {}).items():
        image = str(service.get("image") or "")
        if image.startswith(_OWN_IMAGE):
            expected[name] = image[len(_OWN_IMAGE) :].split(":", 1)[0]
        elif service.get("build"):
            expected[name] = name
    return expected


def overlay_problems(base: Path, overlay: Path) -> list[str]:
    expected = images_this_project_makes(load_compose(base))
    named = load_compose(overlay).get("services") or {}
    problems = [
        f"{svc}: built or run from an own image, but not in {overlay.name}"
        for svc in sorted(set(expected) - set(named))
    ]
    problems += [
        f"{svc}: in {overlay.name}, but {base.name} neither builds it nor runs an own image"
        for svc in sorted(set(named) - set(expected))
    ]
    for svc in sorted(set(expected) & set(named)):
        entry = named[svc] or {}
        want = f"${{AI_COUNCIL_IMAGE_REGISTRY}}/{expected[svc]}:${{AI_COUNCIL_IMAGE_TAG}}"
        if entry.get("image") != want:
            problems.append(f"{svc}: image is {entry.get('image')!r}, want {want!r}")
        if "build" not in reset_keys(overlay, svc):
            problems.append(f"{svc}: does not take build: away with `build: !reset null`")
        if entry.get("pull_policy") != "missing":
            problems.append(f"{svc}: pull_policy is {entry.get('pull_policy')!r}, want 'missing'")
    return problems


def test_the_images_overlay_names_every_image_this_project_builds() -> None:
    assert images_this_project_makes(load_compose(_BASE)), "no service is built — the population reader is broken"
    problems = overlay_problems(_BASE, _OVERLAY)
    assert not problems, "\n".join(problems)


def test_the_gate_sees_a_forgotten_service_and_a_kept_build(tmp_path: Path) -> None:
    base = tmp_path / "docker-compose.yml"
    base.write_text(
        "services:\n"
        "  web:\n    build:\n      context: ..\n      dockerfile: services/web/Dockerfile\n"
        "  job:\n    build:\n      context: ..\n      dockerfile: services/job/Dockerfile\n"
        "  migrator-a:\n    image: ai-council/migrator:latest\n    pull_policy: build\n"
        "  migrator-b:\n    image: ai-council/migrator:latest\n"
        "  db:\n    image: postgres:15-alpine\n",
        encoding="utf-8",
    )
    overlay = tmp_path / "docker-compose.images.yml"
    overlay.write_text(
        "services:\n"
        "  web:\n    image: ${AI_COUNCIL_IMAGE_REGISTRY}/web:${AI_COUNCIL_IMAGE_TAG}\n    pull_policy: missing\n"
        "    build: !reset null\n"
        "  migrator-a:\n    image: ${AI_COUNCIL_IMAGE_REGISTRY}/migrator:${AI_COUNCIL_IMAGE_TAG}\n"
        "    pull_policy: missing\n    build: null\n"
        "  migrator-b:\n    image: ${AI_COUNCIL_IMAGE_REGISTRY}/migrator-b:${AI_COUNCIL_IMAGE_TAG}\n"
        "    pull_policy: build\n    build: !reset null\n"
        "  db:\n    image: ${AI_COUNCIL_IMAGE_REGISTRY}/db:${AI_COUNCIL_IMAGE_TAG}\n    pull_policy: missing\n"
        "    build: !reset null\n",
        encoding="utf-8",
    )
    assert overlay_problems(base, overlay) == [
        "job: built or run from an own image, but not in docker-compose.images.yml",
        "db: in docker-compose.images.yml, but docker-compose.yml neither builds it nor runs an own image",
        "migrator-a: does not take build: away with `build: !reset null`",
        "migrator-b: image is '${AI_COUNCIL_IMAGE_REGISTRY}/migrator-b:${AI_COUNCIL_IMAGE_TAG}', "
        "want '${AI_COUNCIL_IMAGE_REGISTRY}/migrator:${AI_COUNCIL_IMAGE_TAG}'",
        "migrator-b: pull_policy is 'build', want 'missing'",
    ]
