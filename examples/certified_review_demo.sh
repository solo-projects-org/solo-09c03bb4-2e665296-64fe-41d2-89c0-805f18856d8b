#!/usr/bin/env bash
# 端到端演示：出数端带凭证出数 -> 复核端仅凭原请求和带凭证结果复核。
# 复核实例不调用任何极值求解，只做精确分数的见证表与对偶凭证核对。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}/.."

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

RESULT_FILE="${TMP_DIR}/certified_result.json"
REVIEW_FILE="${TMP_DIR}/review_request.json"

echo "== 1. 出数端：请求最优性凭证（query 参数方式） =="
curl -sS -X POST "${BASE_URL}/api/v1/assessments?certificates=true" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json \
  -o "${RESULT_FILE}"

echo "返回结果中的凭证字段（最小值界）："
python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(json.dumps(d['minimum']['optimality_certificate'], ensure_ascii=False, indent=2))" "${RESULT_FILE}"

echo
echo "== 2. 组装复核请求：原请求 + 带凭证结果（复核端无需出数端） =="
python3 - "${RESULT_FILE}" "${REVIEW_FILE}" <<'PY'
import json
import sys

result_path, review_path = sys.argv[1], sys.argv[2]
original_request = json.load(open("examples/request.json", encoding="utf-8"))
certified_result = json.load(open(result_path, encoding="utf-8"))
review_request = {"request": original_request, "result": certified_result}
with open(review_path, "w", encoding="utf-8") as handle:
    json.dump(review_request, handle, ensure_ascii=False, indent=2)
print(f"复核请求已写入 {review_path}")
PY

echo
echo "== 3. 复核端：独立复核（不重跑极值求解） =="
curl -sS -X POST "${BASE_URL}/api/v1/reviews" \
  -H 'Content-Type: application/json' \
  --data-binary @"${REVIEW_FILE}"
echo

echo
echo "== 4. 同样的请求，不带凭证选项时响应保持原样（无 optimality_certificate） =="
curl -sS -X POST "${BASE_URL}/api/v1/assessments" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json \
  | python3 -c "import json,sys; d=json.load(sys.stdin); print('minimum 含凭证字段:', 'optimality_certificate' in d['minimum']); print('certificates_included 字段:', d.get('certificates_included'))"

echo
echo "== 5. 错误结果复核演示：把最大值见证表伪装成最小值，必须被拒绝 =="
python3 - "${RESULT_FILE}" "${TMP_DIR}/tampered_result.json" <<'PY'
import copy
import json
import sys

source, target = sys.argv[1], sys.argv[2]
data = json.load(open(source, encoding="utf-8"))
# 最大值见证表本身可行、率差也算得对，但它不是最小值。
data["minimum"]["schedule"] = copy.deepcopy(data["maximum"]["schedule"])
data["minimum"]["difference"] = copy.deepcopy(data["maximum"]["difference"])
for key in ("fraction", "value", "difference_fraction"):
    data["minimum"][key] = data["maximum"][key]
data["minimum"]["numerator"] = data["maximum"]["numerator"]
data["minimum"]["denominator"] = data["maximum"]["denominator"]
with open(target, "w", encoding="utf-8") as handle:
    json.dump(
        {
            "request": json.load(open("examples/request.json", encoding="utf-8")),
            "result": data,
        },
        handle,
        ensure_ascii=False,
    )
PY
curl -sS -i -X POST "${BASE_URL}/api/v1/reviews" \
  -H 'Content-Type: application/json' \
  --data-binary @"${TMP_DIR}/tampered_result.json" | head -n 20
