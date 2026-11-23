"""Check the project's Zan source layering without reading or building the SDK."""

import re
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = ROOT / "src"
LAYERS = ("Core", "Models", "Training", "Tasks", "Evaluation", "Application",
          "Infrastructure", "Cli", "Verification")
DEPENDENCIES = {
    "Core": set(),
    "Models": {"Core"},
    "Training": {"Core", "Models"},
    "Tasks": {"Core"},
    "Evaluation": {"Core", "Tasks"},
    "Application": {"Core", "Models", "Training", "Tasks", "Evaluation"},
    "Infrastructure": {"Core", "Models", "Training", "Tasks", "Evaluation", "Application"},
    "Cli": set(LAYERS) - {"Cli"},
    "Verification": set(LAYERS) - {"Verification", "Cli"},
    "Main": set(LAYERS),
}
INNER_LAYERS = {"Core", "Models", "Training", "Tasks", "Evaluation", "Application"}
NAME = r"[A-Za-z_]\w*"
QUALIFIED_NAME = rf"{NAME}(?:\s*\.\s*{NAME})*"
NAMESPACE = re.compile(rf"\bnamespace\s+({QUALIFIED_NAME})\s*[;{{]")
USING = re.compile(rf"\busing\s+(?:({NAME})\s*=\s*)?({QUALIFIED_NAME})\s*;")
QUALIFIED_REFERENCE = re.compile(rf"\b{NAME}(?:\s*\.\s*{NAME})+")
TYPE_DECLARATION = re.compile(r"\b(?:class|interface|struct|enum)\s+([A-Za-z_]\w*)")
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*\b")
NON_CODE = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|@"(?:""|[^"])*"|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'')
# Explicit type names distinguish System.Math members from System.IO namespaces.
# Unknown qualified external types fail closed; extend this table when needed.
EXTERNAL_TYPES = {
    "System": {
        "Array", "Boolean", "Byte", "Char", "Convert", "Double", "Exception",
        "ArgumentException", "ArgumentOutOfRangeException", "InvalidOperationException",
        "Int16", "Int32", "Int64", "Math", "Object", "Random", "SByte", "Single",
        "String", "UInt16", "UInt32", "UInt64",
    },
    "System.Collections.Generic": {"Dictionary", "HashSet", "KeyValuePair", "List", "Queue", "Stack"},
    "Ai.Tensor": {"Tensor"},
    "System.Numerics": {"MathUtil"},
}
EXTERNAL_ROOTS = {namespace.split(".")[0] for namespace in EXTERNAL_TYPES}
IO_TYPES = {
    "File", "Directory", "Path", "FileInfo", "DirectoryInfo", "FileStream", "MemoryStream",
    "Stream", "StreamReader", "StreamWriter", "BinaryReader", "BinaryWriter", "TextReader",
    "TextWriter", "Console", "Environment", "Process", "ProcessStartInfo",
}


def code_only(source):
    """Preserve line positions while excluding comments and string/character literals."""
    return NON_CODE.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), source)


def dependency_references(code):
    """Keep import targets and expand aliases before inspecting qualified uses."""
    imports = [(match[1], tuple(IDENTIFIER.findall(match[2]))) for match in USING.finditer(code)]
    aliases = {alias: target for alias, target in imports if alias}

    def resolve(parts):
        visited = set()
        while parts[0] in aliases:
            alias = parts[0]
            if alias in visited:
                raise ValueError(f"cyclic namespace/type alias: {alias}")
            visited.add(alias)
            parts = aliases[alias] + parts[1:]
        return parts

    for _, target in imports:
        yield resolve(target), True
    body = USING.sub("", NAMESPACE.sub("", code))
    for reference in QUALIFIED_REFERENCE.findall(body):
        yield resolve(tuple(IDENTIFIER.findall(reference))), False


def external_namespace(parts):
    for namespace, types in EXTERNAL_TYPES.items():
        prefix = tuple(namespace.split("."))
        if parts == prefix or (parts[:len(prefix)] == prefix
                               and len(parts) > len(prefix) and parts[len(prefix)] in types):
            return namespace
    return None


class ArchitectureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = sorted(SOURCE_ROOT.rglob("*.zan"))
        if not cls.sources:
            raise ValueError(f"no Zan project sources under {SOURCE_ROOT}")
        cls.code = {path: code_only(path.read_text(encoding="utf-8-sig")) for path in cls.sources}
        cls.layers = {}
        cls.symbol_layers = defaultdict(set)
        for path, code in cls.code.items():
            relative = path.relative_to(SOURCE_ROOT)
            layer = "Main" if len(relative.parts) == 1 else relative.parts[0]
            cls.layers[path] = layer
            for symbol in TYPE_DECLARATION.findall(code):
                cls.symbol_layers[symbol].add(layer)
        print(f"ARCHITECTURE checking {len(cls.sources)} project sources under {SOURCE_ROOT}", flush=True)

    def allowed(self, layer):
        return DEPENDENCIES[layer] | {layer}

    def test_directories_and_namespaces(self):
        self.assertEqual(sorted(path.name for path in SOURCE_ROOT.iterdir() if path.is_file()), ["Main.zan"],
                         "src root must contain only Main.zan")
        directories = {path.name for path in SOURCE_ROOT.iterdir() if path.is_dir()}
        self.assertEqual(directories, set(LAYERS), "source directories must match the documented layers")
        counts = defaultdict(int)
        for path, code in self.code.items():
            with self.subTest(source=str(path)):
                layer = self.layers[path]
                self.assertIn(layer, DEPENDENCIES, "unknown source layer")
                counts[layer] += 1
                namespaces = NAMESPACE.findall(code)
                if layer == "Main":
                    self.assertEqual(path.name, "Main.zan")
                    self.assertTrue(not namespaces or namespaces == ["Growth"],
                                    "Main may be global or declare the Growth namespace")
                else:
                    self.assertEqual(namespaces, [f"Growth.{layer}"],
                                     "source namespace must match its directory")
        for layer in LAYERS:
            self.assertGreater(counts[layer], 0, f"{layer} must contain project source")

    def test_namespace_dependencies(self):
        for path, code in self.code.items():
            layer = self.layers[path]
            if layer not in DEPENDENCIES:
                continue
            with self.subTest(source=str(path)):
                for parts, imported in dependency_references(code):
                    reference = ".".join(parts)
                    if parts[0] == "Growth":
                        self.assertGreaterEqual(len(parts), 2,
                                                f"{path}: do not import the umbrella Growth namespace")
                        self.assertIn(parts[1], LAYERS, f"{path}: unknown project namespace {reference}")
                        target = parts[1]
                    elif parts[0] in LAYERS:
                        target = parts[0]
                    else:
                        target = None
                    if target is not None:
                        self.assertIn(target, self.allowed(layer),
                                      f"{path}: {layer} cannot depend on {reference}")
                    elif layer in INNER_LAYERS and (imported or parts[0] in EXTERNAL_ROOTS):
                        if parts[0] in self.symbol_layers:
                            self.assertTrue(self.symbol_layers[parts[0]] & self.allowed(layer),
                                            f"{path}: {layer} cannot depend on {reference}")
                            continue
                        allowed = {"System", "System.Collections.Generic", "System.Numerics"}
                        if layer == "Models":
                            allowed.add("Ai.Tensor")
                        self.assertIn(external_namespace(parts), allowed,
                                      f"{path}: unsupported inner-layer dependency {reference}")

    def test_project_type_dependencies(self):
        """Check unqualified and aliased project types as well as explicit imports."""
        for path, code in self.code.items():
            layer = self.layers[path]
            if layer not in DEPENDENCIES:
                continue
            body = USING.sub(lambda match: match[2], NAMESPACE.sub("", code))
            for symbol in set(IDENTIFIER.findall(body)) & self.symbol_layers.keys():
                targets = self.symbol_layers[symbol]
                with self.subTest(source=str(path), symbol=symbol):
                    self.assertTrue(targets & self.allowed(layer),
                                    f"{path}: {layer} references {symbol} from forbidden layers {sorted(targets)}")

    def test_inner_layers_exclude_json_and_io(self):
        for path, code in self.code.items():
            layer = self.layers[path]
            if layer not in INNER_LAYERS:
                continue
            with self.subTest(source=str(path)):
                self.assertIsNone(re.search(r"\bSystem\.(?:IO|Json|Net|Diagnostics)(?:\.|\b)", code),
                                  f"{path}: inner layer references JSON/IO or process infrastructure")
                identifiers = set(IDENTIFIER.findall(code))
                self.assertFalse(identifiers & IO_TYPES,
                                 f"{path}: inner layer references IO types {sorted(identifiers & IO_TYPES)}")
                self.assertFalse(any(symbol == "Json" or symbol.startswith("Json") for symbol in identifiers),
                                 f"{path}: JSON belongs at the Infrastructure/CLI/Verification boundary")


class ArchitectureRegressionTests(unittest.TestCase):
    """Inject snippets into the same checks used for the real source tree."""

    def check_source(self, layer, source):
        path = SOURCE_ROOT / layer / "Injected.zan"
        checker = ArchitectureTests()
        checker.code = {path: code_only(f"namespace Growth.{layer};\n" + source)}
        checker.layers = {path: layer}
        checker.symbol_layers = {
            "AgentCli": {"Cli"}, "RuleWorld": {"Tasks"}, "Numeric": {"Core"},
            "NeuralModel": {"Models"}, "Experiment": {"Application"},
        }
        checker.test_namespace_dependencies()
        checker.test_project_type_dependencies()
        checker.test_inner_layers_exclude_json_and_io()

    def test_forbidden_project_alias_targets_and_relative_namespaces(self):
        cases = (
            ("Infrastructure", "using Entry = Growth.Cli.AgentCli; Entry entry;"),
            ("Infrastructure", "using Entry = Cli . AgentCli; Entry entry;"),
            ("Infrastructure", "using C = Cli; C.AgentCli entry;"),
            ("Infrastructure", "Cli.AgentCli entry;"),
            ("Infrastructure", "using Cli; AgentCli entry;"),
            ("Infrastructure", "using Entry = AgentCli; Entry entry;"),
            ("Models", "using Oracle = Tasks.RuleWorld; Oracle world;"),
            ("Models", "using Oracle = RuleWorld; Oracle world;"),
        )
        for layer, source in cases:
            with self.subTest(layer=layer, source=source):
                with self.assertRaisesRegex(AssertionError, "cannot depend|forbidden layers"):
                    self.check_source(layer, source)

    def test_forbidden_external_qualified_references_and_aliases(self):
        for source in (
            "Ai.Tensor.Tensor tensor;",
            "using T = Ai.Tensor.Tensor; T tensor;",
            "using T = Ai.Tensor; T.Tensor tensor;",
            "using S = System; S.Net.Http.HttpClient client;",
            "System . IO . File.ReadAllText(path);",
            "using F = System.IO.File; F.ReadAllText(path);",
            "System.Threading.Thread thread;",
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(AssertionError, "unsupported inner-layer dependency"):
                    self.check_source("Evaluation", source)

    def test_permitted_aliases_qualified_types_and_non_code(self):
        cases = (
            ("Infrastructure", "using E = Growth.Application.Experiment; E experiment;"),
            ("Models", "using N = Core.Numeric; N.Clamp(value);"),
            ("Training", "using M = Models; M.NeuralModel model;"),
            ("Models", "using T = Ai.Tensor.Tensor; T tensor;"),
            ("Evaluation", "System.Math.Abs(value); System.Collections.Generic.List<int> items;"),
            ("Evaluation", "using S = System; S.Math.Abs(value);"),
            ("Evaluation", '// Ai.Tensor.Tensor\n/* System.IO.File */\n"Cli.AgentCli";'),
        )
        for layer, source in cases:
            with self.subTest(layer=layer, source=source):
                self.check_source(layer, source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
