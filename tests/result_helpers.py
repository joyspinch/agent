"""Independent artifact schemas, inference math and frozen evaluation cases."""

import json
import math
import struct
from pathlib import Path

MODES = ("frozen", "sgd", "replay", "memory", "affine")
NEURAL_MODES = MODES[:3]
LOCAL_MODES = ("local-sgd", "local-replay")
DIAGNOSTIC_MODES = ("local-adagrad", "square-sgd", "square-adagrad")
SQUARE_MODES = ("square-sgd", "square-adagrad")
ADAGRAD_MODES = ("local-adagrad", "square-adagrad")
BASIS_MODES = ("basis-square", "basis-sine", "basis-absolute", "basis-selected")
SELECTIVE_MODES = ("basis-guarded", "basis-expanded")
SHARED_ARCHITECTURE = "residual-tanh-transition-v1"
LOCAL_ARCHITECTURE = "local-residual-tanh-transition-v1"
SQUARE_ARCHITECTURE = "square-local-residual-tanh-transition-v1"
BASIS_ARCHITECTURE = "selected-basis-transition-v1"
EXPANSION_ARCHITECTURE = "guarded-expansion-transition-v1"
SELECTIVE_PREDICTION_KIND = "selective-transition-v1"
FEATURE_PI = 3.141592653589793
EXPERIMENTS = {
    1: "bounded-affine-continual-learning-v1",
    2: "bounded-local-continual-learning-v2",
    3: "bounded-nonlinear-diagnostics-v3",
    4: "bounded-feature-selection-v4",
    5: "bounded-feature-expansion-v5",
}
LEGACY_RESOURCE_FIELDS = (
    "parameterBytesPerNeuralModel", "gradientBytesPerNeuralModel", "activationBytesPerNeuralModel",
    "replayRecordNumericPayloadBound", "currentBatchNumericPayloadBound",
    "affineStatisticsNumericPayload", "scope",
)
RESOURCE_SCOPE = (
    "Numeric payload estimates only; excludes ARC headers, containers, JSON, runtime and evaluator allocations"
)
FEATURE_RESOURCE_SCOPE = (
    "Fixed numeric payload only; shared by all four basis modes; excludes object headers and report copies"
)
EXPANSION_RESOURCE_SCOPE = (
    "Fixed numeric payload only; two inference models share one training state; excludes object headers, "
    "containers, report copies, observed process memory and artifact sizes"
)
METRIC_FIELDS = ("compositionMae", "compositionMaxError", "successRate", "trajectoryMae")
COUNTER_FIELDS = (
    "outOfRange", "optimizerSteps", "sampleUpdates", "compositionCount", "memoryQueries", "memoryHits",
)
CHECKPOINT_FIELDS = (
    "schemaVersion", "architecture", "hiddenSize", "operationCount", "weights", "initialWeights",
    "optimizerSteps", "sampleUpdates", "trainingResumeSupported",
)
BASIS_CHECKPOINT_FIELDS = (
    "schemaVersion", "architecture", "featureLibraryVersion", "operationCount",
    "featureKinds", "coefficients", "trainingResumeSupported",
)
EXPANSION_CHECKPOINT_FIELDS = (
    "schemaVersion", "architecture", "featureLibraryVersion", "operationCount", "featureLimit",
    "statuses", "featureKinds", "coefficients", "trainingResumeSupported",
)
SELECTIVE_METRIC_FIELDS = (
    "mode", "singleAccepted", "singleCount", "singleCoverage", "singleMae", "compositionCount",
    "compositionAccepted", "compositionCoverage", "compositionMae", "compositionMaxError",
    "conditionalSuccessRate", "overallSuccessRate", "trajectorySteps", "totalTrajectorySteps",
    "trajectoryMae", "pendingRefusals", "modelRefusals", "domainRefusals", "outOfRange",
)
PREDICTION_TOLERANCE = 1e-10


def load_json(path):
    def reject_constant(value):
        raise ValueError(f"{path}: non-finite JSON constant {value}")

    with Path(path).open(encoding="utf-8-sig") as stream:
        document = json.load(stream, parse_constant=reject_constant)
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return document


def integer(value, name, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name}: expected integer >= {minimum}, got {value!r}")
    return value


def number(value, name):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name}: expected finite number, got {value!r}")
    return value


def schema(document, name):
    if integer(document.get("schemaVersion"), f"{name}.schemaVersion") != 1:
        raise ValueError(f"{name}: unsupported schemaVersion")


def protocol_version(config):
    version = integer(config.get("protocolVersion", 1), "config.protocolVersion", 1)
    if version not in EXPERIMENTS:
        raise ValueError("config.protocolVersion is unsupported")
    return version


def modes_for(config):
    """Numeric result modes only; selective refusal has its own measurement contract."""
    version = protocol_version(config)
    modes = MODES if version == 1 else (*MODES, *LOCAL_MODES, "quadratic")
    if version >= 3:
        modes = (*modes, *DIAGNOSTIC_MODES)
    return (*modes, *BASIS_MODES) if version >= 4 else modes


def neural_modes_for(config):
    version = protocol_version(config)
    modes = NEURAL_MODES if version == 1 else (*NEURAL_MODES, *LOCAL_MODES)
    return (*modes, *DIAGNOSTIC_MODES) if version >= 3 else modes


def basis_modes_for(config):
    return BASIS_MODES if protocol_version(config) >= 4 else ()


def selective_modes_for(config):
    return SELECTIVE_MODES if protocol_version(config) == 5 else ()


def persisted_modes_for(config):
    """Numeric inference checkpoints only; neural artifact sets remain separately observable."""
    return (*neural_modes_for(config), *basis_modes_for(config))


def isolated_modes_for(config):
    version = protocol_version(config)
    if version == 1:
        return ()
    return ("local-sgd", *DIAGNOSTIC_MODES) if version >= 3 else ("local-sgd",)


def architecture_for_mode(mode):
    if mode in NEURAL_MODES:
        return SHARED_ARCHITECTURE
    if mode in (*LOCAL_MODES, "local-adagrad"):
        return LOCAL_ARCHITECTURE
    if mode in SQUARE_MODES:
        return SQUARE_ARCHITECTURE
    if mode in BASIS_MODES:
        return BASIS_ARCHITECTURE
    if mode in SELECTIVE_MODES:
        return EXPANSION_ARCHITECTURE
    raise ValueError(f"unsupported checkpoint mode: {mode}")


def neural_shape(config, architecture):
    version = protocol_version(config)
    if architecture == SHARED_ARCHITECTURE:
        hidden = config["hiddenSize"]
        return hidden, 7 * hidden + 1, 4 * hidden + 1
    if architecture == LOCAL_ARCHITECTURE and version >= 2:
        hidden = config["localHiddenSize"]
        stride = 3 * hidden + 1
        return hidden, 4 * stride, stride
    if architecture == SQUARE_ARCHITECTURE and version >= 3:
        hidden = config["squareHiddenSize"]
        stride = 4 * hidden + 1
        return hidden, 4 * stride, stride
    raise ValueError(f"unsupported neural architecture for protocol {version}: {architecture}")


def architecture_modes_for(config):
    """Use one neural checkpoint per architecture for neural shape/rejection checks."""
    version = protocol_version(config)
    modes = ("replay", "local-replay") if version >= 2 else ("replay",)
    return (*modes, "square-sgd") if version >= 3 else modes


def validate_config(config):
    schema(config, "config")
    version = protocol_version(config)
    for key in (
        "hiddenSize", "updatesPerStage", "batchSize", "replayCapacity",
        "evaluationGridSize", "compositionsPerLength", "benchmarkIterations",
    ):
        integer(config.get(key), f"config.{key}", 1)
    if version >= 2:
        local_hidden = integer(config.get("localHiddenSize"), "config.localHiddenSize", 1)
        if 4 * (3 * local_hidden + 1) != 7 * config["hiddenSize"] + 1:
            raise ValueError("shared/local parameter counts must match")
    if version >= 3:
        square_hidden = integer(config.get("squareHiddenSize"), "config.squareHiddenSize", 1)
        if 4 * (4 * square_hidden + 1) != 7 * config["hiddenSize"] + 1:
            raise ValueError("shared/local/square parameter counts must match")
        if number(config.get("adagradEpsilon"), "config.adagradEpsilon") != 1e-8:
            raise ValueError("config.adagradEpsilon must be 1e-8 for protocol 3/4/5")
    integer(config.get("trainingGridSize"), "config.trainingGridSize", 2)
    if version == 5:
        if not 8 <= config["trainingGridSize"] <= 1024 or config["trainingGridSize"] % 4:
            raise ValueError("protocol 5 training grid must be divisible by four and in 8..1024")
        for field in ("expansionMaximumMse", "expansionMaximumAbsoluteError"):
            if not 0 < number(config.get(field), f"config.{field}") < 1:
                raise ValueError(f"config.{field} must be in (0,1)")
    integer(config.get("maximumCompositionLength"), "config.maximumCompositionLength", 2)
    if config["batchSize"] % 2:
        raise ValueError("config.batchSize must be even for half-current/half-history replay")
    for key in (
        "learningRate", "successTolerance", "gradientTolerance", "predictionRestoreTolerance",
    ):
        if number(config.get(key), f"config.{key}") <= 0:
            raise ValueError(f"config.{key} must be positive")
    seeds = config.get("seeds")
    if not isinstance(seeds, list) or not seeds:
        raise ValueError("config.seeds must be a nonempty array")
    for seed in seeds:
        integer(seed, "config.seeds[]")
    if len(set(seeds)) != len(seeds):
        raise ValueError("config.seeds must be distinct")
    rules = config.get("rules")
    if not isinstance(rules, list) or len(rules) != 4:
        raise ValueError("config.rules must contain exactly four operations")
    names = []
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("name"), str) or not rule["name"]:
            raise ValueError("every rule needs a nonempty name")
        names.append(rule["name"])
        slope = number(rule.get("slope"), "rule.slope")
        offset = number(rule.get("offset"), "rule.offset")
        quadratic = number(rule.get("quadratic", 0), "rule.quadratic")
        additions = [number(rule.get(field, 0), f"rule.{field}")
                     for field in ("sine", "absolute", "cubic")]
        expansion = [number(rule.get(field, 0), f"rule.{field}")
                     for field in ("inputSine", "inputAbsolute")]
        if version == 1 and quadratic != 0:
            raise ValueError("protocol 1 requires affine rules")
        if version < 4 and any(value != 0 for value in additions):
            raise ValueError("sine/absolute/cubic terms require protocol 4")
        if version < 5 and any(value != 0 for value in expansion):
            raise ValueError("inputSine/inputAbsolute terms require protocol 5")
        if version >= 4 and sum(abs(value) for value in (slope, offset, quadratic, *additions, *expansion)) > 1:
            raise ValueError("protocol 4/5 rule coefficient absolute sum must not exceed one")
    if len(set(names)) != 4:
        raise ValueError("rule names must be distinct")


def grids(config):
    n, m = config["trainingGridSize"], config["evaluationGridSize"]
    training = [-1.0 + 2.0 * i / (n - 1) for i in range(n)]
    evaluation = [-0.97 + 1.94 * (i + 0.5) / m for i in range(m)]
    return training, evaluation


def evaluation_cases(config):
    """Yield the declared evaluation inputs and operation sequences in their exact order."""
    evaluation = grids(config)[1]
    for operation in range(4):
        for value in evaluation:
            yield value, (operation,)
    for length in range(2, config["maximumCompositionLength"] + 1):
        possibilities = 4 ** length
        for index in range(min(config["compositionsPerLength"], possibilities)):
            code = (index * 73 + length * 19) % possibilities
            operations = tuple((code // (4 ** step)) % 4 for step in range(length))
            grid_index = (index * 7 + length * 3) % len(evaluation)
            yield evaluation[grid_index], operations


def checkpoint_weights(checkpoint, config, mode=None):
    schema(checkpoint, "checkpoint")
    architecture = checkpoint.get("architecture")
    hidden, count, _ = neural_shape(config, architecture)
    if mode is not None:
        if mode not in neural_modes_for(config):
            raise ValueError(f"checkpoint mode is unsupported: {mode}")
        if architecture != architecture_for_mode(mode):
            raise ValueError(f"checkpoint.architecture disagrees with mode {mode}")
    if integer(checkpoint.get("hiddenSize"), "checkpoint.hiddenSize", 1) != hidden:
        raise ValueError("checkpoint.hiddenSize disagrees with config")
    if integer(checkpoint.get("operationCount"), "checkpoint.operationCount") != 4:
        raise ValueError("checkpoint.operationCount must be four")
    weights = checkpoint.get("weights")
    if not isinstance(weights, list) or len(weights) != count:
        raise ValueError(f"checkpoint.weights must be an array of exactly {count} numbers")
    for weight in weights:
        number(weight, "checkpoint.weights[]")
    return weights


def basis_checkpoint(checkpoint):
    """Validate the complete inference-only basis schema; return its twelve coefficients."""
    schema(checkpoint, "basis checkpoint")
    if set(checkpoint) != set(BASIS_CHECKPOINT_FIELDS):
        raise ValueError("basis checkpoint fields disagree with the frozen schema")
    if checkpoint.get("architecture") != BASIS_ARCHITECTURE:
        raise ValueError("basis checkpoint has an unsupported architecture")
    if integer(checkpoint.get("featureLibraryVersion"), "checkpoint.featureLibraryVersion") != 1:
        raise ValueError("basis checkpoint has an unsupported feature library version")
    if integer(checkpoint.get("operationCount"), "checkpoint.operationCount") != 4:
        raise ValueError("checkpoint.operationCount must be four")
    kinds, coefficients = checkpoint.get("featureKinds"), checkpoint.get("coefficients")
    if not isinstance(kinds, list) or len(kinds) != 4:
        raise ValueError("checkpoint.featureKinds must contain exactly four integers")
    for kind in kinds:
        if integer(kind, "checkpoint.featureKinds[]") > 2:
            raise ValueError("checkpoint.featureKinds[] must be in 0..2")
    if not isinstance(coefficients, list) or len(coefficients) != 12:
        raise ValueError("checkpoint.coefficients must contain exactly twelve numbers")
    for coefficient in coefficients:
        if abs(number(coefficient, "checkpoint.coefficients[]")) > 1000:
            raise ValueError("checkpoint.coefficients[] must have absolute value <= 1000")
    if checkpoint.get("trainingResumeSupported") is not False:
        raise ValueError("basis checkpoint must explicitly disable training resume")
    return coefficients


def expansion_checkpoint(checkpoint, mode=None):
    """Validate active and canonical inactive blocks without looking at labels or evidence."""
    schema(checkpoint, "expansion checkpoint")
    if set(checkpoint) != set(EXPANSION_CHECKPOINT_FIELDS):
        raise ValueError("expansion checkpoint fields disagree with the frozen schema")
    if checkpoint.get("architecture") != EXPANSION_ARCHITECTURE:
        raise ValueError("expansion checkpoint has an unsupported architecture")
    if integer(checkpoint.get("featureLibraryVersion"), "checkpoint.featureLibraryVersion") != 2:
        raise ValueError("expansion checkpoint has an unsupported feature library version")
    if integer(checkpoint.get("operationCount"), "checkpoint.operationCount") != 4:
        raise ValueError("checkpoint.operationCount must be four")
    limit = integer(checkpoint.get("featureLimit"), "checkpoint.featureLimit")
    if limit not in (3, 6):
        raise ValueError("checkpoint.featureLimit must be three or six")
    if mode is not None:
        if mode not in SELECTIVE_MODES or limit != (3 if mode == SELECTIVE_MODES[0] else 6):
            raise ValueError("checkpoint.featureLimit disagrees with selective mode")
    statuses, kinds, coefficients = (checkpoint.get(field) for field in ("statuses", "featureKinds", "coefficients"))
    for field, values, length in (("statuses", statuses, 4), ("featureKinds", kinds, 4),
                                  ("coefficients", coefficients, 12)):
        if not isinstance(values, list) or len(values) != length:
            raise ValueError(f"checkpoint.{field} must contain exactly {length} values")
    for coefficient in coefficients:
        if abs(number(coefficient, "checkpoint.coefficients[]")) > 1000:
            raise ValueError("checkpoint.coefficients[] must have absolute value <= 1000")
    for operation, (status, kind) in enumerate(zip(statuses, kinds)):
        if integer(status, "checkpoint.statuses[]") > 2 or type(kind) is not int:
            raise ValueError("invalid expansion checkpoint status or feature kind")
        block = coefficients[operation * 3:operation * 3 + 3]
        if status == 1:
            if not 0 <= kind < limit:
                raise ValueError("accepted checkpoint feature is outside its feature limit")
        elif kind != -1 or any(value != 0.0 for value in block):
            raise ValueError("inactive checkpoint block must have feature -1 and zero coefficients")
    if checkpoint.get("trainingResumeSupported") is not False:
        raise ValueError("expansion checkpoint must explicitly disable training resume")
    return coefficients


def basis_value(state, kind):
    if type(kind) is not int or not 0 <= kind <= 2:
        raise ValueError(f"unsupported feature kind: {kind!r}")
    if kind == 0:
        return state * state
    if kind == 1:
        return math.sin(FEATURE_PI * state)
    return abs(state)


def expansion_value(state, kind):
    """The fixed one-level grammar; no task/operation information enters a feature."""
    number(state, "expansion feature input")
    if type(kind) is not int or not 0 <= kind < 6:
        raise ValueError(f"unsupported expansion feature kind: {kind!r}")
    return basis_value(state, kind) if kind < 3 else state * basis_value(state, kind - 3)


def basis_step(checkpoint, state, operation):
    """Pure inference, using only an already validated checkpoint and the input."""
    if integer(operation, "basis operation") >= 4:
        raise ValueError("basis operation must be in 0..3")
    number(state, "basis input")
    start = operation * 3
    offset, slope, amplitude = checkpoint["coefficients"][start:start + 3]
    return number(offset + slope * state + amplitude * basis_value(state, checkpoint["featureKinds"][operation]),
                  "Python basis prediction")


def selective_refusal(checkpoint, state, operation):
    if integer(operation, "selective operation") >= 4:
        raise ValueError("selective operation must be in 0..3")
    number(state, "selective input")
    if not -1.0 <= state <= 1.0:
        return 3
    status = checkpoint["statuses"][operation]
    return 0 if status == 1 else (1 if status == 0 else 2)


def selective_step(checkpoint, state, operation):
    """Pure inference; refusal never supplies a numerical fallback."""
    reason = selective_refusal(checkpoint, state, operation)
    if reason:
        raise ValueError(f"selective prediction refused with reason {reason}")
    start = operation * 3
    offset, slope, amplitude = checkpoint["coefficients"][start:start + 3]
    return number(offset + slope * state + amplitude * expansion_value(state, checkpoint["featureKinds"][operation]),
                  "Python selective prediction")


def neural_step(weights, hidden, state, operation, architecture=SHARED_ARCHITECTURE):
    if architecture == SQUARE_ARCHITECTURE:
        start = operation * (4 * hidden + 1)
        output = state + weights[start + 4 * hidden]
        for j in range(hidden):
            preactivation = weights[start + j] * state + weights[start + hidden + j]
            preactivation += weights[start + 2 * hidden + j] * state * state
            output += weights[start + 3 * hidden + j] * math.tanh(preactivation)
        return output
    if architecture == LOCAL_ARCHITECTURE:
        start = operation * (3 * hidden + 1)
        output = state + weights[start + 3 * hidden]
        for j in range(hidden):
            activation = math.tanh(weights[start + j] * state + weights[start + hidden + j])
            output += weights[start + 2 * hidden + j] * activation
        return output
    if architecture != SHARED_ARCHITECTURE:
        raise ValueError(f"unsupported neural architecture: {architecture}")
    residual = 0.0
    for j in range(hidden):
        activation = math.tanh(
            weights[j] * state + weights[hidden + operation * hidden + j]
            + weights[5 * hidden + j]
        )
        residual += weights[6 * hidden + j] * activation
    return state + weights[7 * hidden] + residual


def prediction_step(checkpoint, state, operation):
    if checkpoint["architecture"] == BASIS_ARCHITECTURE:
        return basis_step(checkpoint, state, operation)
    if checkpoint["architecture"] == EXPANSION_ARCHITECTURE:
        return selective_step(checkpoint, state, operation)
    return neural_step(checkpoint["weights"], checkpoint["hiddenSize"], state, operation,
                       checkpoint["architecture"])


def square_batch_gradient(weights, hidden, inputs, operations, targets):
    """Differentiate batch MSE independently from the optimizer and saved trace."""
    count = len(inputs)
    if not count or len(operations) != count or len(targets) != count:
        raise ValueError("square gradient requires a nonempty, aligned batch")
    gradient = [0.0] * len(weights)
    for state, operation, target in zip(inputs, operations, targets):
        start = operation * (4 * hidden + 1)
        prediction = neural_step(weights, hidden, state, operation, SQUARE_ARCHITECTURE)
        output_gradient = 2.0 * (prediction - target)
        for j in range(hidden):
            preactivation = weights[start + j] * state + weights[start + hidden + j]
            preactivation += weights[start + 2 * hidden + j] * state * state
            activation = math.tanh(preactivation)
            local = output_gradient * weights[start + 3 * hidden + j] * (1.0 - activation * activation)
            gradient[start + j] += local * state
            gradient[start + hidden + j] += local
            gradient[start + 2 * hidden + j] += local * state * state
            gradient[start + 3 * hidden + j] += output_gradient * activation
        gradient[start + 4 * hidden] += output_gradient
    return [value / count for value in gradient]


def oracle_step(config, state, operation):
    rule = config["rules"][operation]
    affine = rule["slope"] * state + rule["offset"]
    quadratic = rule.get("quadratic", 0)
    result = affine if quadratic == 0 else quadratic * state * state + affine
    # Keep the legacy floating-point operation order, including skipping every zero new term.
    if rule.get("sine", 0) != 0:
        result += rule["sine"] * math.sin(FEATURE_PI * state)
    if rule.get("absolute", 0) != 0:
        result += rule["absolute"] * abs(state)
    if rule.get("cubic", 0) != 0:
        result += rule["cubic"] * state * state * state
    if rule.get("inputSine", 0) != 0:
        result += rule["inputSine"] * state * math.sin(FEATURE_PI * state)
    if rule.get("inputAbsolute", 0) != 0:
        result += rule["inputAbsolute"] * state * abs(state)
    return result


def neural_prediction_records(config, checkpoint):
    """Reconstruct evaluation traces using only config and the saved inference weights."""
    records = []
    for initial, operations in evaluation_cases(config):
        expected = predicted = initial
        expected_steps, predicted_steps = [], []
        for operation in operations:
            expected = oracle_step(config, expected, operation)
            predicted = neural_step(checkpoint["weights"], checkpoint["hiddenSize"], predicted,
                                    operation, checkpoint["architecture"])
            expected_steps.append(number(expected, "Python oracle prediction"))
            predicted_steps.append(number(predicted, "Python neural prediction"))
        records.append({"input": initial, "operations": list(operations),
                        "expected": expected_steps, "predicted": predicted_steps})
    return records


def basis_prediction_records(config, checkpoint):
    records = []
    for initial, operations in evaluation_cases(config):
        expected = predicted = initial
        expected_steps, predicted_steps = [], []
        for operation in operations:
            expected = oracle_step(config, expected, operation)
            predicted = basis_step(checkpoint, predicted, operation)
            expected_steps.append(number(expected, "Python oracle prediction"))
            predicted_steps.append(predicted)
        records.append({"input": initial, "operations": list(operations),
                        "expected": expected_steps, "predicted": predicted_steps})
    return records


def selective_prediction_record(checkpoint, initial, operations):
    """Predict a prefix from model/input only; there is deliberately no oracle argument."""
    number(initial, "selective initial input")
    if not isinstance(operations, (tuple, list)) or not operations:
        raise ValueError("selective operations must be nonempty")
    for operation in operations:
        if integer(operation, "selective operation") >= 4:
            raise ValueError("selective operation must be in 0..3")
    state, reason = initial, 0
    predicted = []
    for operation in operations:
        reason = selective_refusal(checkpoint, state, operation)
        if reason:
            break
        state = selective_step(checkpoint, state, operation)
        predicted.append(state)
    accepted = len(predicted)
    return {"input": initial, "operations": list(operations),
            "predicted": predicted + [None] * (len(operations) - accepted),
            "acceptedSteps": accepted, "refusalReason": reason}


def selective_prediction_records(config, checkpoint):
    records = []
    for initial, operations in evaluation_cases(config):
        record = selective_prediction_record(checkpoint, initial, operations)
        expected, state = [], initial
        for operation in operations:
            state = oracle_step(config, state, operation)
            expected.append(number(state, "Python selective oracle prediction"))
        record["expected"] = expected
        records.append(record)
    return records


def validate_selective_record(record, with_expected=True):
    fields = {"input", "operations", "predicted", "acceptedSteps", "refusalReason"}
    if with_expected:
        fields.add("expected")
    if not isinstance(record, dict) or set(record) != fields:
        raise ValueError("selective record fields disagree with the frozen schema")
    number(record["input"], "selective record.input")
    operations, predicted = record["operations"], record["predicted"]
    if not isinstance(operations, list) or not operations:
        raise ValueError("selective record.operations must be a nonempty array")
    for operation in operations:
        if integer(operation, "selective record.operations[]") >= 4:
            raise ValueError("selective operation must be in 0..3")
    if not isinstance(predicted, list) or len(predicted) != len(operations):
        raise ValueError("selective predicted shape must match operations")
    accepted = integer(record["acceptedSteps"], "selective record.acceptedSteps")
    reason = integer(record["refusalReason"], "selective record.refusalReason")
    if accepted > len(operations) or reason > 3 or ((reason == 0) != (accepted == len(operations))):
        raise ValueError("selective refusal and accepted prefix disagree")
    for value in predicted[:accepted]:
        number(value, "selective record accepted prediction")
    if any(value is not None for value in predicted[accepted:]):
        raise ValueError("selective refused suffix must contain only null")
    if with_expected:
        expected = record["expected"]
        if not isinstance(expected, list) or len(expected) != len(operations):
            raise ValueError("selective expected trajectory must remain complete")
        for value in expected:
            number(value, "selective record.expected[]")


def parameter_bits(weights):
    """Keep signed zero observable when checking immutable parameter snapshots."""
    return struct.pack(f"<{len(weights)}d", *weights)


def derive_metrics(records, tolerance):
    single = [[] for _ in range(4)]
    final_errors, trajectory_errors = [], []
    for record in records:
        errors = [abs(a - b) for a, b in zip(record["expected"], record["predicted"])]
        if len(errors) == 1:
            single[record["operations"][0]].append(errors[0])
        else:
            final_errors.append(errors[-1])
            trajectory_errors.extend(errors)
    if any(not group for group in single) or not final_errors:
        raise ValueError("prediction records must cover all single operations and compositions")
    return {
        "singleMae": [math.fsum(group) / len(group) for group in single],
        "compositionMae": math.fsum(final_errors) / len(final_errors),
        "compositionMaxError": max(final_errors),
        "successRate": sum(error <= tolerance for error in final_errors) / len(final_errors),
        "trajectoryMae": math.fsum(trajectory_errors) / len(trajectory_errors),
        "compositionCount": len(final_errors),
        "outOfRange": sum(abs(value) > 1.0 for record in records for value in record["predicted"]),
    }


def derive_selective_metrics(records, tolerance):
    """Condition endpoints on completion; count every accepted composition prefix step."""
    if number(tolerance, "selective success tolerance") <= 0:
        raise ValueError("selective success tolerance must be positive")
    single_counts, single_errors = [0] * 4, [[] for _ in range(4)]
    final_errors, trajectory_errors = [], []
    refusals = [0] * 4
    compositions = requested_steps = out_of_range = 0
    for record in records:
        validate_selective_record(record)
        accepted, reason = record["acceptedSteps"], record["refusalReason"]
        predictions = record["predicted"][:accepted]
        errors = [abs(expected - actual) for expected, actual in zip(record["expected"], predictions)]
        refusals[reason] += 1
        out_of_range += sum(abs(value) > 1.0 for value in predictions)
        if len(record["operations"]) == 1:
            operation = record["operations"][0]
            single_counts[operation] += 1
            single_errors[operation].extend(errors)
        else:
            compositions += 1
            requested_steps += len(record["operations"])
            trajectory_errors.extend(errors)
            if reason == 0:
                final_errors.append(errors[-1])
    if not compositions or any(count == 0 for count in single_counts):
        raise ValueError("selective records must cover all operations and compositions")
    completed = len(final_errors)
    successes = sum(error <= tolerance for error in final_errors)
    return {
        "singleAccepted": [len(group) for group in single_errors], "singleCount": single_counts,
        "singleCoverage": [len(group) / count for group, count in zip(single_errors, single_counts)],
        "singleMae": [math.fsum(group) / len(group) if group else None for group in single_errors],
        "compositionCount": compositions, "compositionAccepted": completed,
        "compositionCoverage": completed / compositions,
        "compositionMae": math.fsum(final_errors) / completed if completed else None,
        "compositionMaxError": max(final_errors) if completed else None,
        "conditionalSuccessRate": successes / completed if completed else None,
        "overallSuccessRate": successes / compositions,
        "trajectorySteps": len(trajectory_errors), "totalTrajectorySteps": requested_steps,
        "trajectoryMae": math.fsum(trajectory_errors) / len(trajectory_errors) if trajectory_errors else None,
        "pendingRefusals": refusals[1], "modelRefusals": refusals[2], "domainRefusals": refusals[3],
        "outOfRange": out_of_range,
    }
