"""Fingerprints, the identity policy of the implementation, and series points (schema §4.3, §4.5).

The identity policy is the default projection, with the subject revision as
its axis; its roles are a document (schemas/identity-policy/0.1.0), and the
implementation has one, here. It is the default of the schema's examples with the
benchmark's revision ignored: the implementation runs only benchmarks in the
subject's own checkout, so that revision is the subject revision, the axis,
and matching it would split every series at every commit.
"""

from .core import sha256_hex
from .core.hashing import canonical
from .projection import Projection, estimate, normalize_remote, reported_coordinates_fingerprint, values  # noqa: F401

# Any change to POLICY_DATA other than its description needs a new
# identity_schema; tests/test_projection.py pins the two together.
POLICY_DATA = {
    "identity_schema": "benchx/benchx-identity/v1",
    "default": "match",
    "paths": {
        "/source/uri": {"normalize": {"rule": "canonical-uri"}},
        "/benchmark/source/uri": {"normalize": {"rule": "canonical-uri"}},
        "/benchmark/revision": "ignore",
        "/coordinates/environment/system/hostname": "ignore",
        "/coordinates/environment/system/os": "ignore",
        "/coordinates/environment/system/libc": "ignore",
        "/coordinates/environment/system/cpu": "ignore",
        "/coordinates/environment/system/gpu": "ignore",
        "/coordinates/environment/system/firmware": "ignore",
        "/coordinates/environment/system/container": "ignore",
        "/coordinates/environment/system/process/cgroup": "ignore",
    },
}
POLICY = Projection(POLICY_DATA, ["/revision/key"])
IDENTITY_SCHEMA = POLICY.identity_schema
MEDIAN = {"name": "median", "method_version": "benchx/median/v1", "input_level": "observations"}
# The estimators the implementation derives series for (schema §4.5). Project
# configuration beside the identity policy, not part of it: the estimator
# enters series_fingerprint on its own, so adding one adds series without
# renaming the policy or changing any existing series.
ESTIMATORS = (MEDIAN,)


def changed_roles(paths: dict | None) -> dict:
    """The roles of `paths` that differ from the implementation's for the same path."""
    return {path: role for path, role in (paths or {}).items() if POLICY_DATA["paths"].get(path) != role}


def policy(paths: dict | None = None) -> dict:
    """The identity policy with a project's roles (`identity_policy.paths` in
    benchx.conf.json) over the implementation's. Its name puts a digest of the
    roles that differ in front of the implementation's, as a profile's does,
    so editing them gives new series and the same roles give the same name."""
    changed = changed_roles(paths)
    if not changed:
        return POLICY_DATA
    return {
        **POLICY_DATA,
        "identity_schema": f"project/{sha256_hex(canonical(changed))[:12]}+{POLICY_DATA['identity_schema']}",
        "paths": {**POLICY_DATA["paths"], **changed},
    }


def series_projection(policy: dict = POLICY_DATA) -> Projection:
    """The projection series follow under `policy`: its roles, along the subject revision."""
    return POLICY if policy is POLICY_DATA else Projection(policy, ["/revision/key"])


def comparison_identity(doc: dict, project: str, projection: Projection = POLICY) -> dict:
    return projection.apply(doc, project).identity


def series_fingerprint(doc: dict, project: str, estimator: dict, projection: Projection = POLICY) -> str:
    return projection.series_fingerprint(
        projection.apply(doc, project), doc["measurement"]["quantity"]["name"], estimator
    )


def points(doc: dict, project: str, projection: Projection = POLICY, estimators=ESTIMATORS) -> list[dict]:
    """The series points a result contributes (§4.5): each of `estimators`
    the implementation can derive from its observations, and each producer
    estimate it carries."""
    if doc["measurement"]["status"] not in ("success", "partial"):
        return []
    projected = projection.apply(doc, project)
    batch, found = values(doc), []
    for estimator in estimators:
        if (value := estimate(estimator, batch)) is not None:
            found.append((estimator, value, "server"))
    for summary in doc["measurement"].get("summaries", []):
        if summary["type"] == "estimate":
            found.append((summary["estimator"], summary["value"], "producer"))
    quantity = doc["measurement"]["quantity"]["name"]
    return [
        {
            "series_fingerprint": projection.series_fingerprint(projected, quantity, estimator),
            "estimator": estimator,
            "value": value,
            "source": source,
            "axis": projected.axis,
            "identity": projected.identity,
            "ignored": projected.ignored,
        }
        for estimator, value, source in found
    ]
