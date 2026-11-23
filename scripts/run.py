"""Compatibility launcher for run.ps1; native development itself needs no Python.

Default: build/current, both builds and selftests, no training. Research now requires
--experiment --output build/runs/<name>. Reference archives must already be unpacked.
All build, capture, verification and manifest logic lives in run.ps1.
"""

import argparse
import shutil
import subprocess
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", help="Zan SDK path; native default is D:/project/zan-lang")
    parser.add_argument("--config", help="config path; native default is config/feature-expansion-a.json")
    parser.add_argument("--output", help="fresh named build/runs/<name>; requires --experiment")
    parser.add_argument("--experiment", action="store_true", help="explicitly run the full Zan experiment")
    experiment_mode = parser.add_mutually_exclusive_group()
    experiment_mode.add_argument("--active-sampling", action="store_true", help="run bounded active sampling; requires --experiment")
    experiment_mode.add_argument("--knowledge-revision", action="store_true", help="run bounded knowledge revision; requires --experiment")
    experiment_mode.add_argument("--program-learning", action="store_true", help="run the independent structure-program experiment; requires --experiment")
    experiment_mode.add_argument("--requirement-learning", action="store_true", help="run the supervised compositional requirement experiment; requires --experiment")
    experiment_mode.add_argument("--requirement-induction", action="store_true", help="infer fixed primitives and bindings from examples; requires --experiment")
    experiment_mode.add_argument(
        "--requirement-method-learning",
        action="store_true",
        help="run the independent requirement-method learning experiment; requires --experiment",
    )
    experiment_mode.add_argument(
        "--list-learning",
        action="store_true",
        help="run list learning (requires --experiment); defaults to config/list-learning.json. "
        "Use --config config/list-learning-active.json for schema 2.",
    )
    experiment_mode.add_argument(
        "--requirement-scale",
        action="store_true",
        help="run requirement scale (requires --experiment); defaults to config/requirement-scale.json",
    )
    parser.add_argument("--independent-verify", action="store_true", help="optional Python research checks; requires --experiment")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build-only", action="store_true", help="format/check/build both variants, without selftests")
    mode.add_argument("--selftest-only", action="store_true", help="build and selftest both variants without training (the default)")
    parser.add_argument("--skip-build", action="store_true", help="reuse only hash-verified build/current executables")
    parser.add_argument("--disable-arc-guard", action="store_true", help="disable ARC Guard for development builds while keeping leak and runtime checks")
    parser.add_argument("--debug-verify", action="store_true", help="also independently verify development artifacts; implies --independent-verify")
    parser.add_argument("--reference", help="existing unpacked archive; implies --independent-verify and requires --experiment")
    arguments = parser.parse_args()
    pwsh = shutil.which("pwsh")
    if not pwsh:
        parser.error("PowerShell 7 (pwsh) is required; use scripts/run.ps1 directly for development without Python")
    command = [pwsh, "-NoProfile", "-File", str(Path(__file__).resolve().with_suffix(".ps1"))]
    for name, native in (
        ("sdk", "Sdk"),
        ("config", "Config"),
        ("output", "Output"),
        ("reference", "Reference"),
    ):
        value = getattr(arguments, name)
        if value is not None:
            command.extend(["-" + native, value])
    for name, native in (
        ("experiment", "Experiment"),
        ("active_sampling", "ActiveSampling"),
        ("knowledge_revision", "KnowledgeRevision"),
        ("program_learning", "ProgramLearning"),
        ("requirement_learning", "RequirementLearning"),
        ("requirement_induction", "RequirementInduction"),
        ("requirement_method_learning", "RequirementMethodLearning"),
        ("list_learning", "ListLearning"),
        ("requirement_scale", "RequirementScale"),
        ("independent_verify", "IndependentVerify"),
        ("build_only", "BuildOnly"),
        ("selftest_only", "SelftestOnly"),
        ("skip_build", "SkipBuild"),
        ("disable_arc_guard", "DisableArcGuard"),
        ("debug_verify", "DebugVerify"),
    ):
        if getattr(arguments, name):
            command.append("-" + native)
    try:
        return subprocess.call(command, shell=False)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
