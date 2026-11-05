"""Inspect ONNX graph/initializer types only. Does not run embedding inference."""
import json
from collections import Counter
from pathlib import Path

import onnx

root = Path(__file__).resolve().parents[1]
results = {}
for dtype, file in {"fp32": "model.onnx", "q8": "model_quantized.onnx", "fp16": "model_fp16.onnx"}.items():
    graph = onnx.load(root / "public/models/Xenova/all-MiniLM-L6-v2/onnx" / file)
    results[dtype] = {
        "operators": dict(Counter(node.op_type for node in graph.graph.node)),
        "initializer_types": dict(Counter(onnx.TensorProto.DataType.Name(item.data_type) for item in graph.graph.initializer)),
        "inspection_library": onnx.__version__,
    }
(root / "evidence/quantization.json").write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("ONNX type inspection saved; no model inference was performed.")
