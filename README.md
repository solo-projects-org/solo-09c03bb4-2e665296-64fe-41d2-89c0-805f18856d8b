# 公交排班结构准点率差核算服务

用 FastAPI 实现的精确核算接口：给定线路类别（行）、时段（列）的合计、少数已知格班次数，以及基期/本期各格的实测班次和准点班次，枚举/优化所有符合排班记录的非负整数排班表，求：

\[
\Delta_{\min}=\min_X \sum_{i,j}\frac{x_{ij}}{S}
\left(\frac{O^{(1)}_{ij}}{N^{(1)}_{ij}}-\frac{O^{(0)}_{ij}}{N^{(0)}_{ij}}\right)
\]

\[
\Delta_{\max}=\max_X \sum_{i,j}\frac{x_{ij}}{S}
\left(\frac{O^{(1)}_{ij}}{N^{(1)}_{ij}}-\frac{O^{(0)}_{ij}}{N^{(0)}_{ij}}\right)
\]

其中 \(S=\sum_i R_i=\sum_j C_j\) 为标准排班总数，范围 \(1\sim100000\)；行、列数均为 \(1\sim6\)。

所有分数均使用 Python `Fraction` 精确计算，不经过浮点优化。极值由精确分数费用流求出；运输网络具有整数性，因此返回的见证表一定是非负整数表。

## 最优性凭证与独立复核

交接准点率报告时，复核方拿得到原始核算请求，但不能调用出数端的极值求解。为此：

- 原核算接口支持**可选**的最优性凭证开关。开启后，上、下界各附一份对偶最优性凭证 `optimality_certificate`；不开启时响应与历史版本完全一致。
- 新增复核接口 `POST /api/v1/reviews`（别名 `/api/v1/review`、`/review`）。复核实例仅凭「原请求 + 带凭证的结果」即可复核，**不重跑任何极值求解**（响应中 `solver_invoked` 恒为 `false`）。

凭证是最小费用流的对偶量，全部以精确分数表示，包含：

| 字段 | 含义 |
| --- | --- |
| `row_potentials` / `column_potentials` | 残量运输网络中行、列节点的对偶势 |
| `reduced_costs` | 各未知格的缩减费用 `边费用 + 行势 − 列势`；固定格与零残量行/列对应的格为 `null` |
| `dual_bound` | 由势与残量合计重算的对偶界，最优时等于见证表目标值 |
| `fixed_objective` / `signed_flow_cost` | 固定格目标与带符号残量流费用，便于独立对账 |

复核端用精确分数依次核对：

1. 原请求可解析、排班结构可行（行列合计、固定格、非负整数）；
2. 两张见证表满足全部排班约束；
3. 用见证表重算两期加权准点率与加权率差，与申报分数逐格核对；
4. 缩减费用可由势精确重算、未饱和边缩减费用非负、互补松弛（见证表排正的格缩减费用必为 0）；
5. 对偶界重算后与见证表目标值相等，从而证明申报值是**真正的极值**。

因此，一张表即使可行、率差也算对了，只要没达到真正极值（凭证不满足互补松弛或对偶界对不上），复核仍会拒绝并在 `reasons` 中逐条说明原因。

缺实测的拦截是**结构性**的：只要某格可能在某张可行表中排正、且任一期缺实测，出数端就退回；复核端会重新计算「可能为正」格集合并执行同一拦截，即使提交的见证表碰巧避开该格也不放行。

### 请求凭证

查询参数或请求体字段均可（默认关闭）：

```bash
curl -sS -X POST "http://127.0.0.1:8000/api/v1/assessments?certificates=true" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json
# 或请求体加 "include_certificates": true，见 examples/request_with_certificates.json
```

### 发起复核

复核请求体固定为 `{"request": <原核算请求>, "result": <带凭证的核算结果>}`：

```bash
./examples/certified_review_demo.sh
# 或指定其他地址：BASE_URL=http://127.0.0.1:18080 ./examples/certified_review_demo.sh
```

复核通过返回 HTTP 200，`status` 为 `verified`；复核未通过返回 HTTP 422，`status` 为 `verification_failed`，`reasons` 给出全部不通过项（如 `complementary_slackness_violation`、`dual_bound_does_not_match_witness`、`difference_mismatch`、`row_total_violation` 等）。原请求本身缺实测时返回 `missing_measurements`，排班冲突时返回 `schedule_conflict`。

## 启动

### Docker Compose

```bash
docker compose up --build
```

服务地址：<http://127.0.0.1:8000>

- 交互式文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/health>
- 主接口：`POST http://127.0.0.1:8000/api/v1/assessments`
- 复核接口：`POST http://127.0.0.1:8000/api/v1/reviews`

核算兼容别名：`/api/v1/evaluate`、`/api/evaluate`、`/evaluate`、`/assess`、`/calculate`。复核兼容别名：`/api/v1/review`、`/api/reviews`、`/api/review`、`/reviews`、`/review`。

也可以直接运行包含正常取界、100000 班边界、缺实测退回和冲突退回的脚本：

```bash
./examples/curl_examples.sh
# 或指定其他地址：BASE_URL=http://127.0.0.1:18080 ./examples/curl_examples.sh
```

### 本地 Uvicorn

```bash
python -m pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## 请求格式

完整示例见 [`examples/request.json`](examples/request.json)：

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json
```

主要字段：

| 字段 | 说明 |
| --- | --- |
| `row_totals` | 各行（线路类别）合计，非负整数，长度 ≤ 6 |
| `column_totals` | 各列（时段）合计，非负整数，长度 ≤ 6 |
| `row_labels` / `column_labels` | 可选标签，仅用于回显和问题定位 |
| `total_shifts` | 可选；若提供，必须等于行/列合计之和，且在 1～100000 |
| `fixed_cells` | 少数已知格：`{"row": 0, "column": 1, "shifts": 2}` |
| `baseline` / `current` | 基期/本期数据 |
| `*.measured_shifts` | 各格实测班次矩阵；`0` 表示该期该格无实测班次 |
| `*.on_time_shifts` | 各格准点班次矩阵，必须满足 `0 <= on_time <= measured` |

坐标约定：JSON 中的 `row`、`column`、`row_index`、`column_index` 默认是 **0 基下标**；`row_number`、`column_number` 为 **1 基编号**。如果调用方希望把普通 `row`/`column` 按 1 基解析，可在请求顶层加 `"index_base": 1` 或 `"one_based": true`；显式 `row_index` 仍保持 0 基。也支持 `row_label` / `route_category` / `time_period` 传标签。

如果排班记录是“矩阵中少数格有数字、其余格为未知”，可改用 `schedule_matrix`（或 `fixed_matrix`），未知格填 `null`。矩阵中的 `0` 表示该格被明确固定为 0。

服务还兼容 `row_sums`、`col_totals`、`known_cells`、`actual_shifts`、`punctual_shifts`、`base`、`previous`、`report` 等常见别名字段。

## 试算取界示例

[`examples/request.json`](examples/request.json) 的行合计 `[2,2,2]`、列合计 `[3,3]`，已知第 1 行第 2 列为 2 班。可行表只有两张：

```text
最小值见证表       最大值见证表
[[0,2],            [[0,2],
 [1,1],             [2,0],
 [2,0]]             [1,1]]
```

实际响应中的关键字段为：

```json
{
  "status": "ok",
  "total_scheduled_shifts": 6,
  "minimum": {
    "fraction": "1/12",
    "difference": {"numerator": 1, "denominator": 12, "fraction": "1/12"},
    "schedule": [[0, 2], [1, 1], [2, 0]]
  },
  "maximum": {
    "fraction": "1/4",
    "difference": {"numerator": 1, "denominator": 4, "fraction": "1/4"},
    "schedule": [[0, 2], [2, 0], [1, 1]]
  }
}
```

每个极值对象还附带该见证表对应的两期加权准点率：

- 最小值表：基期 `1/2`，本期 `7/12`，差 `1/12`
- 最大值表：基期 `1/2`，本期 `3/4`，差 `1/4`

### 100000 班边界

```bash
curl -sS -X POST http://127.0.0.1:8000/evaluate \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_boundary.json
```

该例只有一个格且固定为 `100000` 班，结果唯一：

```text
minimum = maximum = (6/7 - 1/3) = 11/21
schedule = [[100000]]
```

## 退回场景

### 可能排班为正但某期无实测班次

接口先对每个未知格做“强制至少 1 班”的可行性检查，因此列出的是 **所有可能在某张可行表中大于 0 的问题格**，而不只是某一张见证表里的正格。

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_blocked.json
```

返回 HTTP `422`：

```json
{
  "status": "missing_measurements",
  "message": "存在可能排有班次但某一期没有实测班次的格；为避免无依据加权，本次不出数。",
  "blocked_cells": [
    {
      "row": 0,
      "column": 0,
      "row_number": 1,
      "column_number": 1,
      "missing_in": ["current"],
      "baseline_measured_shifts": 4,
      "current_measured_shifts": 0
    },
    {
      "row": 0,
      "column": 1,
      "row_number": 1,
      "column_number": 2,
      "missing_in": ["baseline"],
      "baseline_measured_shifts": 0,
      "current_measured_shifts": 5
    }
  ],
  "result_available": false
}
```

被排班记录明确固定为 0、或由行列合计强制为 0 的格，即使实测缺失也不会拦截核算。

### 排班记录冲突

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_conflict.json
```

行/列合计不一致、已知格超过行列合计、同一格的重复记录数值不同，或扣除已知格后残量运输网络不可行，均返回 HTTP `409`：

```json
{
  "status": "schedule_conflict",
  "message": "排班记录不一致，无法构造任何符合条件的排班表。",
  "conflicts": [
    {"code": "residual_transportation_infeasible"}
  ],
  "feasible": false
}
```

字段类型、矩阵维度、负数、`on_time > measured` 等请求格式/数值语义错误返回 HTTP `422`，`status` 为 `invalid_request`。

如果调用方希望业务退回也使用 HTTP 200，可加查询参数 `?always_200=true`，响应体中仍保留 `status`、`conflicts` 或 `blocked_cells`。

## 正确性核对

核心测试包含：

- 120 组随机小尺寸实例，与穷举所有非负整数排班表得到的最小/最大值逐例比较；
- 比对“可能为正”的格集合与穷举结果；
- 校验返回的每张见证表满足行列合计、固定格和非负整数约束；
- 用见证表重新计算两期加权率和差值，确认与返回分数完全相等；
- 1×1、全固定表、6×6、100000 班性能边界；
- 缺实测退回、结构冲突、非法准点数和 API 别名；
- 凭证生成与独立复核：默认响应不含凭证；开启后上下界各附对偶凭证；
- 复核拒绝场景：可行但非极值的见证表、被篡改的势/缩减费用/对偶界、缺失凭证、违反行列合计或固定格、率差造假；
- 缺实测请求在复核端被同一结构性拦截拒绝，即使见证表避开问题格也不放行。

另有 200 组小尺寸随机实例（穷举对账极值）加 60 组较大实例（凭证复核往返）的离线脚本 `scratch_validate.py`。

运行：

```bash
python -m unittest discover -s tests -v
```

API 测试需要 `fastapi`、`uvicorn`、`httpx`；可使用：

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

## 实现说明 / 待补工作

- 可行性和“某格能否为正”使用 Dinic 最大流。
- 极值使用精确分数费用的 successive shortest-path 最小费用流；最短增广路在**缩减费用**网络上计算，并把每轮最短路距离累加为对偶势。最终势保证每条仍有残量容量的边缩减费用非负、每条承载流量的边缩减费用为零（互补松弛），因此直接构成最优性凭证，无需二次求解。
- 零残量行/列对应的格不可能承载流量，其缩减费用在凭证中记为 `null`，不参与对偶核对；复核端会同时验证这些格在见证表中为零。
- 行列最多各 6、总班次最多 100000 时，本地随机压测单例约在十几毫秒内。
- 复核端只做矩阵核对、精确分数重算和对偶不等式验证，不构造费用流、不调用 `assess`，可部署在没有求解职责的独立实例上。
- 当前接口无鉴权、无持久化，适合内部核算或批处理服务；若上线到真实内网，可补鉴权、审计日志、请求大小限制和速率控制。
- 本仓库交付了 `docker compose.yml` 并校验了 YAML/代码与本地 Uvicorn 实调；当前开发沙箱没有 Docker/Podman 可执行程序和容器 socket，因此未能在该沙箱内实际执行 `docker compose up --build`。在装有 Docker Compose 的环境中可直接运行上文命令。
