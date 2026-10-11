# 基于手机信令定位的染疫人员接触人群排查系统（教学演示）

通过对移动通信信令（基站定位）的时空交集分析，对确诊染疫人员在传染期内
接触过/伴随过的人群进行分级排查——即疫情防控中广泛使用的
**"时空伴随者筛查"** 技术方案的可运行演示。

> ⚠️ 合规声明：本系统全部数据由程序随机模拟生成，设备标识为哈希脱敏值，
> 不涉及任何真实个人。真实信令数据仅能由电信运营商在《个人信息保护法》、
> 《传染病防治法》等法律授权范围内，经脱敏后依法向疾控/流调部门提供。
> 信令排查结果只是**初步筛查线索**，密接判定须结合流调走访、监控视频、
> 支付记录等交叉核实后方可采取隔离措施。

## 一、原理

手机开机即周期性向基站上报信令（位置更新/切换/呼叫等事件），运营商侧
可据此将设备定位到基站覆盖区（城区精度约 50–500m）。排查流程：

```
确诊(设备号, 传染期) ──► 提取病例信令轨迹
                              │
全网信令(时间×空间网格索引) ──► 时空交集计算：|Δt| ≤ 时间窗 且 距离 ≤ 半径
                              │
                    接触样本 ──► 按上报周期折算共处时段(区间并集)
                              │
        风险分级：密切接触者 / 时空伴随者 / 一般接触者
                              │
        输出：筛查名单 CSV + 接触明细 + 汇总报告 + 轨迹示意图
```

关键算法点：

- **时间分桶 × 空间网格索引**：全网点按 `(时间片, 网格)` 建索引，病例每个
  信令点只检索其 3×3 邻域网格、±1 时间片的候选，复杂度近似 O(病例点数×邻域密度)，
  57 万条信令秒级完成；
- **就近样本配对**：每个病例点对每台设备只取时间上最接近的一条上报配对，
  避免时间窗内多条样本重复配对导致共处时长被夸大；
- **分级时长**：各风险等级只统计**本等级判定半径内**的样本时长（密接时长
  只看 ≤300m 的样本），避免把泛化排查圈（1.5km）内的邻域样本算成密接。

## 二、判定标准（默认值，均可通过命令行调整）

| 等级 | 判定 | 处置建议 |
|---|---|---|
| 密切接触者（高） | 最近距离 ≤300m 且 判定半径内累计共处 ≥30 分钟 | 集中隔离，24h 内首检核酸 |
| 时空伴随者（中） | ≤800m 且 累计共处 ≥10 分钟 | 居家健康监测，三天两检 |
| 一般接触者（低） | 1.5km 排查圈内出现过接触样本 | 自我健康监测 14 天 |

> 半径阈值是按"基站定位精度"标定的：信令定位只能精确到基站级，
> 同基站/邻基站共驻留即判为伴随，这正是真实"时空伴随"口径的由来。

## 三、使用方法

```bash
# A. 模拟演示：生成 2000 设备 × 3 天信令 → 3 名确诊 → 排查 → 全套报告
python main.py demo

# B. 真实运营商数据（见第五节）：直连数据源排查
python main.py trace --profile profiles/operator_csv_demo.json --outdir output_real

#    或先落地再反复排查（推荐生产流程）
python main.py ingest --profile profiles/operator_csv_demo.json
python main.py trace --data data/real_signaling.csv.gz --cases-file data/real_cases.json

# C. 运营商侧反查：筛查名单(假名) -> 真实号码（受控操作，见第五节）
python main.py reidentify --registry secrets/registry.json --screening output_real/screening_result.csv

# 调整判定阈值（例如把密接判定收紧到 200m / 45 分钟）
python main.py demo --r-close 200 --dur-close 45
```

## 四、输出文件（`output/`）

| 文件 | 内容 |
|---|---|
| `screening_result.csv` | 筛查名单：设备哈希、风险等级、累计共处时长、最近/平均距离、首末接触时间、主要接触栅格、关联病例、处置建议 |
| `contact_events.csv` | 接触明细（按风险等级优先，最多 2 万条） |
| `report.md` | 汇总报告：病例与传染期、各级人数、重点人员、**算法效果评估**、接触时段分布 |
| `tracing_map.png` | 排查示意图：病例轨迹 + 三级接触人员位置分布 |

`data/` 目录：`signaling.csv.gz`（模拟信令）、`cases.json`（确诊病例与传染期）、
`truth.csv`（基于真实轨迹的接触标签，仅用于评估算法效果）；
真实数据接入时另有 `real_signaling.csv.gz` / `real_cases.json` / `real_meta.json`（ingest 产物）。

## 五、真实运营商数据接入（预留接口）

真实信令的物理形态各异，本系统用**适配器 + 连接描述文件（profile）**隔离差异，
排查算法层完全不感知数据来源：

```
运营商侧                          疾控/排查侧
──────────                       ──────────
信令采集(Probe/XDR)
   │
   ├─ 离线导出 CSV/TSV ──► CsvSignalingSource ─┐
   ├─ 数仓库表 SQL ─────► DbSignalingSource ───┤    基站资源表
   │    (sqlite/pymysql/                        ├─► (LAC/CI→经纬度) ─► 乒乓切换合并
   │     psycopg2)                              │        │
   └─ Kafka 实时流 ─────► KafkaSignalingSource ─┘        ▼
                                          HMAC-SHA256 假名化(同一盐值)
                                                  │
病例推送(疾控API/文件) ─► CaseSource ──假名化──► 时空交集排查 → 筛查名单(假名)
                                                  │
筛查名单+授权函 ──────────返查──────────────► Registry(假名↔号码) → 下发管控通知
```

### 支持的数据源类型（profile 的 `signaling.type`）

| type | 适配器 | 依赖 | 场景 |
|---|---|---|---|
| `csv` | `CsvSignalingSource` | 无 | 批量导出文件（话单/信令批次），支持 gz、自定义分隔符/编码/时间格式 |
| `db` | `DbSignalingSource` | sqlite 零依赖；MySQL 需 `pip install pymysql`；PG 需 `psycopg2` | 直接查询数仓，SQL 支持 `{t_from}/{t_to}` 传染期占位符 |
| `kafka` | `KafkaSignalingSource` | `pip install confluent-kafka` | 准实时滚动排查（JSON 消息体） |

病例信息源（`cases.type`）：`file`（本地 JSON）或 `api`（疾控 HTTP 接口，
支持 token 鉴权与缓存）。字段名全部经 `fields` 映射，无需改动任何代码即可
对接不同运营商的导出规范；真实信令通常只有基站号（LAC/CI/ECI），
由 `station_table` 基站资源表换算坐标（列名支持常见别名自动识别）。

### 预处理（运营商侧口径）

- **乒乓切换合并**：设备在小区边缘会在相邻基站间快速往复，产生"瞬间同基站"
  假接触；接入层对 A,B,A 型单样本偏移自动回填主服务小区；
- **标识假名化**：原始 MSISDN/IMSI 一律 HMAC-SHA256(盐值) 转成 16 位假名，
  病例名单同盐哈希后即可与信令关联；若运营商导出已脱敏（`hash_identity: false`）则直通；
- **审计日志**：ingest / trace / reidentify 每次操作记录到 `audit/audit.log`。

### 合规流程（数据最小化）

1. 运营商在网内完成脱敏与预处理，排查侧只拿到**假名信令**；
2. 疾控用假名完成排查，产出筛查名单（`output_real/screening_result.csv`）；
3. 名单连同授权函回传运营商，由运营商 `reidentify` 反查真实号码并下发通知——
   反查表（`secrets/registry.json`，演示用）只应存在于运营商隔离网段，
   盐值（`secrets/salt.key`）生产环境应托管于 KMS。

### 接入演示（含在仓库中）

```bash
python scripts/make_samples.py        # 生成运营商风格样例(信令/基站表/病例/数仓库)
python main.py ingest --profile profiles/operator_csv_demo.json    # CSV 导出接入
python main.py trace --profile profiles/operator_sqlite_demo.json  # 数仓 SQL 接入
python main.py reidentify --registry secrets/registry.json --screening output_real/screening_result.csv
```

样例场景（300 设备 / 225 基站 / 2 天 / 2 病例：办公室聚集 + 周六商场聚集）：
办公室 8 名同事全部判为密接，商场同基站游客按驻留时长分级，与病例同基站
覆盖区的近邻被判为密接/伴随——与真实"时空伴随"口径一致。
`profiles/operator_mysql.json` 与 `profiles/operator_kafka.json` 为生产模板
（占位参数需替换），未安装对应驱动时给出明确安装指引。

## 六、演示场景与评估

模拟场景内置三条传播链：**病例A** 周末连续两天在商场驻留 5.5 小时（聚集性疫情）、
**病例B** 与同事共享办公点、**病例C** 普通通勤者。评估口径：以"真实轨迹 100m 内
共处 ≥30 分钟"为真实密接，报告会输出高风险筛出的召回率/精确率。

已知局限（报告中会如实体现）：
- 基站级定位精度导致**同站驻留但非近距离**的人员（如同小区不同楼栋邻居）
  会被判为密接——精确率下降，这正是实际工作中"信令初筛 + 流调复核"两级流程存在的原因；
- 乒乓切换（设备在相邻基站间来回附着）会引入少量噪声；
- 关机/无信令设备无法覆盖。

## 七、目录结构

```
epi-tracing/
├── main.py            # CLI 入口（demo / trace / ingest / reidentify）
├── src/
│   ├── datagen.py     # 模拟信令生成（基站、人群作息、聚集场景、真值标签）
│   ├── tracing.py     # 时空交集排查算法（索引、配对、分级）
│   ├── report.py      # 筛查名单/明细/报告/可视化输出
│   └── adapters/      # ★ 真实运营商数据接入层
│       ├── base.py        # 抽象接口 + 记录模型 + 轨迹加载(定位/乒乓合并/假名化)
│       ├── csv_source.py  # CSV/TSV/gz 离线导出适配器
│       ├── db_source.py   # 数仓 SQL 适配器(sqlite/pymysql/psycopg2)
│       ├── kafka_source.py# Kafka 实时流适配器(需 confluent-kafka)
│       ├── cases_source.py# 病例信息源(JSON 文件 / 疾控 HTTP API)
│       ├── station.py     # 基站资源表(LAC/CI→经纬度, 列名自动识别)
│       ├── config.py      # profile 装配(数据源/基站表/病例源)
│       └── security.py    # HMAC 假名化 + 审计日志 + 运营商侧反查表
├── scripts/make_samples.py  # 运营商风格样例数据生成
├── profiles/          # 接入配置：csv/sqlite 演示 + mysql/kafka 生产模板
├── samples/           # 样例：信令导出/基站表/病例文件/SQLite 数仓
├── secrets/           # 盐值与反查表（演示用；生产环境隔离存放）
├── audit/             # 审计日志
├── data/              # 运行时生成的数据
└── output*/           # 排查结果
```
