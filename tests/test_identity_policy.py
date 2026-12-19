"""A project's identity policy: `identity_policy.paths` in benchx.conf.json, its roles
over the implementation's, for series and every comparison profile (schema §4.3)."""

import copy
import json

import pytest

from benchx import cli, compare, config, core, identity
from conftest import cases, make_build
from test_comparator import BASE, FEW, invariants, labeled, result, run

VERSION = "/coordinates/environment/system/facts/version"
IGNORE_VERSION = {VERSION: "ignore"}


def with_version(docs):
    """A collector's summary that follows the tree, as a version built from it does."""
    for d in docs:
        d["coordinates"]["environment"]["system"]["facts"] = {
            "version": "1.0" if d["revision"]["key"] == BASE else "1.1"
        }
    return docs


def revisions(docs, identity_paths=None):
    return compare.compare(
        docs, run_key="run", profile="revisions", baseline=BASE, identity_paths=identity_paths, **FEW
    )


def test_without_project_roles_the_policy_is_the_implementations():
    assert identity.policy() is identity.policy({}) is identity.POLICY_DATA
    # A role the implementation already gives changes nothing, so it does not rename the policy.
    assert identity.policy({"/benchmark/revision": "ignore"}) is identity.POLICY_DATA


def test_project_roles_rename_the_policy_after_what_they_change():
    policy = identity.policy(IGNORE_VERSION)
    assert policy["paths"][VERSION] == "ignore"
    assert policy["paths"]["/coordinates/environment/system/hostname"] == "ignore"  # the implementation's stay
    digest = core.sha256_hex(core.canonical(IGNORE_VERSION))[:12]
    assert policy["identity_schema"] == f"project/{digest}+benchx/benchx-identity/v1"
    assert identity.policy(dict(IGNORE_VERSION))["identity_schema"] == policy["identity_schema"]
    assert identity.policy({VERSION: "match"})["identity_schema"] != policy["identity_schema"]


def test_a_tree_dependent_fact_fails_revisions_unless_the_project_ignores_it():
    assert invariants(revisions(with_version(run()))) == ["sides-agree"]
    doc = revisions(with_version(run()), IGNORE_VERSION)
    assert core.check(doc, "comparison-document") == []
    assert invariants(doc) == [] and doc["units"][0]["verdict"] == "regressed"
    assert doc["identity_schema"] == "benchx/profile/revisions/v1+" + identity.policy(IGNORE_VERSION)["identity_schema"]


def test_the_document_records_the_projects_roles():
    """Its name holds only their digest. Roles the implementation already gives are left out, so one
    comparison has one document however it was asked for."""
    redundant = {"/benchmark/revision": "ignore"}
    assert revisions(run(), {**IGNORE_VERSION, **redundant})["selector"]["params"]["identity_paths"] == IGNORE_VERSION
    assert "identity_paths" not in revisions(run())["selector"]["params"]
    assert revisions(run(), redundant) == revisions(run())


def test_the_profiles_own_roles_still_hold():
    """The project cannot name what a profile needs: environments and variants still match the tree."""
    projection = compare.profile_projection("variants", parameter="n", identity_paths=IGNORE_VERSION)
    assert projection.role(VERSION) == "ignore"
    assert projection.role("/provenance/subject_tree") == projection.role("/revision/key") == "match"
    for path in ("/provenance/subject_tree", "/revision/key"):
        assert core.check(
            {"schema_version": "benchx/config/0.1.0", "identity_policy": {"paths": {path: "ignore"}}}, "config"
        )


def test_environments_still_tells_its_sides_apart_by_the_fact():
    """Roles do not reach inside the environments axis: the version still tells the sides apart."""
    docs = labeled(run(), ("same", "same"))
    for d in docs:
        d["coordinates"]["environment"]["system"]["facts"] = {"version": d["provenance"]["labels"]["build"]}
    doc = compare.compare(
        docs,
        run_key="run",
        profile="environments",
        baseline="plain",
        label="build",
        identity_paths=IGNORE_VERSION,
        **FEW,
    )
    assert invariants(doc) == [] and doc["units"][0]["unmatched_differences"] == [VERSION]


def test_an_ignored_fact_does_not_split_a_series():
    a, b = with_version([result(BASE, 0, 0, 1.0), result("b" * 40, 0, 1, 1.0)])
    projection = identity.series_projection(identity.policy(IGNORE_VERSION))
    assert identity.series_projection() is identity.POLICY
    (before,), (after,) = (identity.points(d, "demo", projection) for d in (a, b))
    assert before["series_fingerprint"] == after["series_fingerprint"]
    assert after["ignored"][VERSION] == "1.1"  # history flags the change on the point
    assert identity.points(a, "demo")[0]["series_fingerprint"] != identity.points(b, "demo")[0]["series_fingerprint"]


def test_the_configuration_gives_the_policy(tmp):
    path = tmp / config.CONFIG_FILE
    path.write_text(json.dumps({"schema_version": "benchx/config/0.1.0", "identity_policy": {"paths": IGNORE_VERSION}}))
    assert config.load(tmp).identity_policy == identity.policy(IGNORE_VERSION)
    path.write_text(
        json.dumps({"schema_version": "benchx/config/0.1.0", "identity_policy": {"paths": {VERSION: "skip"}}})
    )
    with pytest.raises(config.ConfigError):
        config.load(tmp)


def configured(**identity_policy):
    return {"schema_version": "benchx/config/0.1.0", "identity_policy": identity_policy}


def test_a_profiles_roles_go_over_the_shared_ones_for_that_profile_only(tmp):
    hostname = "/coordinates/environment/system/hostname"
    (tmp / config.CONFIG_FILE).write_text(
        json.dumps(
            configured(
                paths={VERSION: "ignore", hostname: "match"},
                profiles={"variants": {"paths": {VERSION: "match"}}, "revisions": {"paths": {hostname: "ignore"}}},
            )
        )
    )
    cfg = config.load(tmp)
    assert cfg.identity_paths() == cfg.identity_paths("environments") == {VERSION: "ignore", hostname: "match"}
    assert cfg.identity_paths("variants") == {VERSION: "match", hostname: "match"}
    assert cfg.identity_paths("revisions") == {VERSION: "ignore", hostname: "ignore"}
    assert cfg.identity_policy == identity.policy(cfg.identity_paths())  # series follow the shared roles


@pytest.mark.parametrize(
    "profiles",
    [
        {"history": {"paths": {}}},
        {"revisions": {VERSION: "ignore"}},
        {"revisions": {"paths": {"/revision/key": "ignore"}}},
    ],
)
def test_bad_profile_roles_are_refused(profiles):
    assert core.check(configured(profiles=profiles), "config")


def test_revisions_may_ignore_what_variants_still_matches(tmp):
    """The version follows the tree, so revisions ignores it; variants has one tree, so it must not change."""
    (tmp / config.CONFIG_FILE).write_text(json.dumps(configured(profiles={"revisions": {"paths": IGNORE_VERSION}})))
    cfg = config.load(tmp)
    assert invariants(revisions(with_version(run()), cfg.identity_paths("revisions"))) == []
    docs = with_version(run())
    for d in docs:
        d["coordinates"]["workload"]["parameters"] = {"role": d["revision"]["key"][0]}
        d["revision"]["key"] = d["provenance"]["subject_tree"] = BASE

    def variants(identity_paths):
        options = {"run_key": "run", "profile": "variants", "baseline": "a", "parameter": "role"}
        return compare.compare(docs, identity_paths=identity_paths, **options, **FEW)

    assert "sides-agree" in invariants(variants(cfg.identity_paths("variants")))
    assert invariants(variants(IGNORE_VERSION)) == []  # nothing else told them apart


def test_bx_series_uses_the_projects_policy(tmp, arrow, capsys):
    results = tmp / "results"
    results.mkdir()
    for n, version in enumerate(("1.0", "1.1")):
        doc = copy.deepcopy(arrow)
        doc["ingest_key"] += f"-{n}"
        doc["coordinates"]["environment"]["system"]["facts"] = {"version": version}
        (results / f"{n}.json").write_text(json.dumps(doc))
    assert cli.main(["ingest", str(results)]) == cli.EXIT_OK

    def series():
        capsys.readouterr()
        assert cli.main(["series"]) == cli.EXIT_OK
        return [line for line in capsys.readouterr().out.splitlines() if "median" in line]

    assert len(series()) == 2
    (tmp / config.CONFIG_FILE).write_text(json.dumps(configured(profiles={"revisions": {"paths": IGNORE_VERSION}})))
    assert len(series()) == 2  # a profile's roles are for its comparisons
    (tmp / config.CONFIG_FILE).write_text(
        json.dumps({"schema_version": "benchx/config/0.1.0", "identity_policy": {"paths": IGNORE_VERSION}})
    )
    assert len(series()) == 1


def test_config_show_names_the_policy(tmp, capsys):
    assert cli.main(["config", "show"]) == cli.EXIT_OK
    assert "identity policy            benchx/benchx-identity/v1  (default)" in capsys.readouterr().out
    (tmp / config.CONFIG_FILE).write_text(
        json.dumps({"schema_version": "benchx/config/0.1.0", "identity_policy": {"paths": IGNORE_VERSION}})
    )
    assert cli.main(["config", "show"]) == cli.EXIT_OK
    name = identity.policy(IGNORE_VERSION)["identity_schema"]
    assert f"identity policy            {name}  (file + default)" in capsys.readouterr().out
    (tmp / config.CONFIG_FILE).write_text(json.dumps(configured(profiles={"revisions": {"paths": IGNORE_VERSION}})))
    assert cli.main(["config", "show"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "identity policy            benchx/benchx-identity/v1  (default)" in out
    assert f"identity policy, revisions {name}  (file + default)" in out


def test_bx_compare_uses_the_projects_policy_in_both_modes(repo, tmp, capsys):
    """Two commits built differently: not comparable until the project ignores the build option."""
    base = make_build(tmp / "build-base", repo["wt-base"], cases())
    head = make_build(tmp / "build-head", repo["wt-head"], cases(), hardened=True)
    measure = [f"{base}:{repo['wt-base']}", f"{head}:{repo['wt-head']}", "--adapter", "google-benchmark"]
    measure += ["--suite", "demo-bench", "--rounds", "4"]
    read = ["--baseline", repo["base"]]

    def compared(run_key, *argv):
        capsys.readouterr()
        argv = ["compare", "--profile", "revisions", "--run-key", run_key, *argv, "--json"]
        assert cli.main(argv) == cli.EXIT_OK
        return json.loads(capsys.readouterr().out)

    assert "sides-agree" in invariants(compared("without", *measure))
    paths = {"/coordinates/subject/configuration": "ignore"}
    conf = tmp / config.CONFIG_FILE
    conf.write_text(json.dumps(configured(profiles={"revisions": {"paths": paths}})))
    measured = compared("with", *measure)
    assert invariants(measured) == [] and measured["units"]
    assert measured["selector"]["params"]["identity_paths"] == paths
    assert compared("with", *read) == measured
    assert invariants(compared("without", *read)) == []  # the same results, read again under the project's roles
    conf.write_text(json.dumps(configured(profiles={"variants": {"paths": paths}})))
    assert "sides-agree" in invariants(compared("with", *read))  # another profile's roles do not apply
