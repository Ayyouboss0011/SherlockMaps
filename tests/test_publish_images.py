"""Structural tests for the GHCR image publishing feature (F04).

These tests do not run Docker or the workflow. They verify that the
publishing workflow, the Dockerfiles it references, and the
docker-compose.yml image references stay consistent with each other, so a
rename in one place cannot silently break the others.
"""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "publish-images.yml"
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"

EXPECTED_OWNER = "ayyouboss0011"
EXPECTED_REGISTRY = "ghcr.io"


def _load_workflow() -> dict:
    assert WORKFLOW_PATH.is_file(), "publish-images.yml workflow is missing"
    with WORKFLOW_PATH.open() as handle:
        data = yaml.safe_load(handle)
    assert isinstance(data, dict), "workflow did not parse to a mapping"
    return data


def _matrix_entries(workflow: dict) -> dict:
    job = workflow["jobs"]["build-and-push"]
    entries = job["strategy"]["matrix"]["include"]
    assert isinstance(entries, list) and entries, "matrix include is empty"
    return {entry["name"]: entry for entry in entries}


@pytest.fixture(scope="module")
def workflow() -> dict:
    return _load_workflow()


@pytest.fixture(scope="module")
def compose() -> dict:
    with COMPOSE_PATH.open() as handle:
        data = yaml.safe_load(handle)
    assert isinstance(data, dict), "docker-compose.yml did not parse"
    return data


def test_workflow_exists_and_parses(workflow):
    assert workflow["name"] == "Publish Docker images"


def test_workflow_triggers_on_main_and_tags(workflow):
    on = workflow.get("on") or workflow.get(True)
    assert on is not None, "no triggers defined"
    push = on["push"]
    assert push["branches"] == ["main"]
    assert push["tags"] == ["v*"]
    assert "workflow_dispatch" in on


def test_workflow_has_package_write_permission(workflow):
    perms = workflow["permissions"]
    assert perms["packages"] == "write"
    assert perms["contents"] == "read"


def test_workflow_builds_both_images(workflow):
    matrix = _matrix_entries(workflow)
    assert set(matrix) == {"crawler", "dashboard"}


@pytest.mark.parametrize(
    ("name", "image"),
    [
        ("crawler", f"{EXPECTED_REGISTRY}/{EXPECTED_OWNER}/sherlockmaps-crawler"),
        ("dashboard", f"{EXPECTED_REGISTRY}/{EXPECTED_OWNER}/sherlockmaps-dashboard"),
    ],
)
def test_image_names_are_lowercase_ghcr(workflow, name, image):
    matrix = _matrix_entries(workflow)
    actual = matrix[name]["image"]
    assert actual == image
    assert actual == actual.lower(), "GHCR image names must be lowercase"
    assert actual.startswith(f"{EXPECTED_REGISTRY}/{EXPECTED_OWNER}/")


@pytest.mark.parametrize("name", ["crawler", "dashboard"])
def test_dockerfile_paths_exist(workflow, name):
    matrix = _matrix_entries(workflow)
    entry = matrix[name]
    dockerfile = REPO_ROOT / entry["dockerfile"]
    context = REPO_ROOT / entry["context"]
    assert dockerfile.is_file(), f"{entry['dockerfile']} does not exist"
    assert context.is_dir(), f"{entry['context']} is not a directory"


def test_build_step_pushes_and_tags(workflow):
    job = workflow["jobs"]["build-and-push"]
    build_steps = [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("docker/build-push-action")
    ]
    assert len(build_steps) == 1, "expected exactly one build-push step"
    build = build_steps[0]["with"]
    assert build["push"] is True
    assert "tags" in build and "labels" in build


def test_tag_strategy_covers_releases_and_main(workflow):
    job = workflow["jobs"]["build-and-push"]
    meta_steps = [
        step
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("docker/metadata-action")
    ]
    assert len(meta_steps) == 1
    tags = meta_steps[0]["with"]["tags"]
    assert "type=semver,pattern={{version}}" in tags
    assert "type=raw,value=latest,enable={{is_default_branch}}" in tags
    assert "type=edge" in tags
    assert "type=sha" in tags


def test_compose_references_published_images(compose):
    services = compose["services"]
    crawler_image = services["crawler"]["image"]
    ui_image = services["leadgenui"]["image"]
    assert crawler_image == f"{EXPECTED_REGISTRY}/{EXPECTED_OWNER}/sherlockmaps-crawler:latest"
    assert ui_image == f"{EXPECTED_REGISTRY}/{EXPECTED_OWNER}/sherlockmaps-dashboard:latest"


def test_compose_images_match_workflow_images(workflow, compose):
    matrix = _matrix_entries(workflow)
    services = compose["services"]
    crawler_image = services["crawler"]["image"].split(":")[0]
    ui_image = services["leadgenui"]["image"].split(":")[0]
    assert crawler_image == matrix["crawler"]["image"]
    assert ui_image == matrix["dashboard"]["image"]


def test_compose_services_keep_build_sections(compose):
    services = compose["services"]
    assert services["crawler"]["build"]["context"] == "./core"
    assert services["leadgenui"]["build"]["context"] == "./LeadGenUI"


def test_workflow_and_compose_owners_agree(workflow, compose):
    matrix = _matrix_entries(workflow)
    for entry in matrix.values():
        owner = entry["image"].split("/")[1]
        assert owner == EXPECTED_OWNER
    for service in compose["services"].values():
        owner = service["image"].split("/")[1]
        assert owner == EXPECTED_OWNER
