"""Export just the 16 kHz branch of the validated local Silero model. Build time only."""

import hashlib
import sys
from pathlib import Path

import onnx
from onnx import numpy_helper

source = Path(sys.argv[1]).read_bytes()
if (
    hashlib.sha256(source).hexdigest()
    != "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
):
    raise SystemExit("Expected the specific Silero VAD ONNX file from the Mac bundle")
graph = onnx.load_model_from_string(source).graph
params = {
    p.name[4:]: numpy_helper.to_array(p)
    for n in graph.node
    if n.op_type == "If"
    for attr in n.attribute
    if attr.name == "then_branch"
    for p in attr.g.initializer
    if p.name.startswith("16k/")
}
shapes = {}
for i, (inputs, outputs) in enumerate(((129, 128), (128, 64), (64, 64), (64, 128))):
    shapes[f"encoder.{i}.reparam_conv.weight"] = (outputs, inputs, 3)
    shapes[f"encoder.{i}.reparam_conv.bias"] = (outputs,)
for kind, shape in (("weight", (512, 128)), ("bias", (512,))):
    for name in ("ih", "hh"):
        shapes[f"decoder.rnn.{kind}_{name}"] = shape
shapes["decoder.decoder.2.weight"] = (1, 128, 1)
shapes["decoder.decoder.2.bias"] = (1,)
if not all(
    params[name].shape == shape and params[name].dtype == "float32" for name, shape in shapes.items()
):
    raise ValueError("Unexpected tensors")
blob = b"".join(params[k].astype("<f4").tobytes() for k in shapes)
Path(sys.argv[2]).write_bytes(blob)
print("silero16", len(blob), hashlib.sha256(blob).hexdigest())
