import type { SiteLocale } from "@/lib/i18n";

export type FeatureId =
  | "automation"
  | "recovery"
  | "branching"
  | "replay"
  | "grading"
  | "config-lock"
  | "archive"
  | "sharing"
  | "plugins"
  | "environments";

export type ChapterId = "setup" | "execution" | "evidence";

export type CarouselEntry = {
  id: FeatureId;
  name: string;
  desc: string;
};

export type FeatureItem = {
  id: FeatureId;
  title: string;
  description: string;
  details: readonly (readonly [string, string])[];
};

export type ChapterDef = {
  id: ChapterId;
  num: string;
  title: string;
  cards: readonly FeatureId[];
};

export type FeatureDocTarget = {
  route: string;
  anchor: string;
  chapter: ChapterId;
};

export const FEATURE_DOC_TARGETS: Record<FeatureId, FeatureDocTarget> = {
  "config-lock": {
    route: "/docs/reference/config-fields",
    anchor: "feature-config-lock",
    chapter: "setup",
  },
  plugins: {
    route: "/docs/run/switch-agent",
    anchor: "feature-plugins",
    chapter: "setup",
  },
  environments: {
    route: "/docs/agents/environments",
    anchor: "feature-environments",
    chapter: "setup",
  },
  grading: {
    route: "/docs/author/write-evaluator",
    anchor: "feature-grading",
    chapter: "setup",
  },
  automation: {
    route: "/docs/getting-started/install",
    anchor: "feature-automation",
    chapter: "execution",
  },
  recovery: {
    route: "/docs/run/single-task",
    anchor: "feature-recovery",
    chapter: "execution",
  },
  branching: {
    route: "/docs/run/single-task",
    anchor: "feature-branching",
    chapter: "execution",
  },
  replay: {
    route: "/docs/run/single-task",
    anchor: "feature-replay",
    chapter: "execution",
  },
  archive: {
    route: "/docs/reference/results-and-pass",
    anchor: "feature-archive",
    chapter: "evidence",
  },
  sharing: {
    route: "/docs/share/hub",
    anchor: "feature-sharing",
    chapter: "evidence",
  },
};

export const landingCopy = {
  "zh-CN": {
    metaTitle: "ageval · 可组合、持久化的长程智能体评测框架",
    metaDescription:
      "以可编程任务脚本和声明式插件解耦任务、Harness、环境与模型，启动前校验契约并锁定配置；配对活动日志与文件快照支持长程任务断点恢复、模型分叉与终端重放。",
    skip: "跳到正文",
    navAria: "页面导航",
    nav: {
      setup: "配置与评分",
      execution: "长程恢复",
      evidence: "证据共享",
      faq: "常见问题",
      docs: "文档",
      hub: "Hub",
      repo: "GitHub",
      menu: "目录",
      lang: "EN",
      themeToDark: "切换到深色模式",
      themeToLight: "切换到浅色模式",
    },
    hero: {
      titleLines: ["可组合、持久化的", "长程智能体评测框架"] as readonly [string, string],
      highlights: ["可组合", "持久化"] as readonly [string, string],
      descLines: [
        "以可编程任务脚本与声明式插件解耦模型、Harness 与环境，启动前锁定契约。",
        "配对活动日志与文件快照，支持长程任务断点恢复、模型分叉与终端重放。",
      ] as readonly [string, string],
      repo: "打开仓库",
      demo: "查看演示",
      hub: "前往 Hub",
      docs: "阅读文档",
      demoAria:
        "产品演示视频：可组合、持久化的长程智能体评测框架，通过插件切换待测 Agent，并在中断后按检查点恢复运行",
      demoClose: "关闭",
      startAria: "开始使用",
      startTabs: ["快速开始", "安装源码"] as readonly [string, string],
      copyLabel: "复制",
      copiedLabel: "已复制",
      readDoc: "查看文档",
    },
    carousel: {
      aria: "评测能力",
      prev: "上一张",
      next: "下一张",
      details: "查看详情",
      entries: [
        {
          id: "automation",
          name: "长程任务",
          desc: "用可编程任务脚本编排多轮与多角色流程，活动日志逐步记录执行轨迹。",
        },
        {
          id: "recovery",
          name: "断点恢复",
          desc: "从检查点还原工作区，接续已完成的步骤。",
        },
        {
          id: "branching",
          name: "模型分叉",
          desc: "从同一检查点切换模型，对比后续的执行路径。",
        },
        {
          id: "replay",
          name: "终端重放",
          desc: "在新环境中重放终端操作，定位首次出现差异的步骤。",
        },
        {
          id: "grading",
          name: "独立评分",
          desc: "运行结束后，评分器按任务规则独立检验交付物。",
        },
        {
          id: "config-lock",
          name: "配置锁定",
          desc: "运行前校验插件和模型参数，保存本次评测的完整配置。",
        },
        {
          id: "archive",
          name: "证据归档",
          desc: "从评分结果追溯运行配置、工具调用与交付物。",
        },
        {
          id: "sharing",
          name: "Hub 托管与共享",
          desc: "发布版本化基准与配置，支持云沙箱托管评测与证据级榜单对比。",
        },
        {
          id: "plugins",
          name: "智能体插件",
          desc: "通过插件切换 Harness 与模型，沿用相同的任务代码。",
        },
        {
          id: "environments",
          name: "运行环境",
          desc: "同一份任务可以在本机、容器或远程环境中运行。",
        },
      ] as readonly CarouselEntry[],
    },
    chapters: [
      {
        id: "setup",
        num: "01",
        title: "评测配置与评分",
        cards: ["config-lock", "plugins", "environments", "grading"],
      },
      {
        id: "execution",
        num: "02",
        title: "长程执行与恢复",
        cards: ["automation", "recovery", "branching", "replay"],
      },
      {
        id: "evidence",
        num: "03",
        title: "证据归档与共享",
        cards: ["archive", "sharing"],
      },
    ] as readonly ChapterDef[],
    features: {
      "config-lock": {
        id: "config-lock",
        title: "配置锁定",
        description: "启动前静态校验插件接口、环境能力依赖与模型参数契约，并锁定完整配置。",
        details: [
          ["契约预检", "在准备环境前核验插件依赖（inject）与模型参数契约，拦截不兼容组合。"],
          ["配置比对", "保存锁定配置与摘要，支持恢复核验，并定位模型、Harness 或环境的差异。"],
        ],
      },
      plugins: {
        id: "plugins",
        title: "智能体切换",
        description: "固定可编程任务脚本与评分规则，通过声明式插件对比不同模型和 Harness。",
        details: [
          ["ACP 与协议接入", "通过 ACP 接入 Pi、Codex、Claude Code、OpenCode，或经 HTTP 直连模型。"],
          ["插件扩展", "沿用同一任务接口运行 DSH、NOOA、mini-SWE-agent、Terminus2 与 OpenHands。"],
        ],
      },
      environments: {
        id: "environments",
        title: "运行环境",
        description: "环境插件封装底层后端细节，同一份数据集可在本机、容器与云沙箱间迁移。",
        details: [
          ["多后端切换", "按任务需要选用本机、Docker、E2B、Daytona 或 SSH，无需改写任务代码。"],
          ["统一生命周期", "环境插件负责准备工作区、文件传输、命令执行与退出时的统一清理。"],
        ],
      },
      grading: {
        id: "grading",
        title: "独立评分",
        description: "求解结束后封存会话，由独立评分器基于工作区交付物判定 PASS 或 FAIL。",
        details: [
          ["参考答案隔离", "参考材料在求解阶段保持隐藏，仅在评分阶段载入，支持独立评分容器。"],
          ["双评分策略", "在评分脚本中编写确定性检验，或调用独立配置的裁判角色评审交付物。"],
        ],
      },
      automation: {
        id: "automation",
        title: "可编程任务与长程执行",
        description:
          "通过 Python SDK 按抽象角色编排多轮与多角色流程，配合内置技能自动转换基准并持久记录长程轨迹。",
        details: [
          ["基准编写与技能", "独立编写任务与评分脚本，借助配套技能辅助转换基准与调度批量评测。"],
          ["活动日志", "逐步持久化记录调用与结果，与文件快照配对支撑长程任务的恢复与核查。"],
        ],
      },
      recovery: {
        id: "recovery",
        title: "断点恢复",
        description: "长程任务中断后，借助配对的活动日志与文件快照从最近恢复点继续推进。",
        details: [
          ["跳过已完成步骤", "沿用原锁定配置，直接复用日志中已完成的调用结果，避免从头重跑。"],
          ["会话与工作区还原", "优先重连可用的原环境；环境失效时重建并从检查点还原工作区与会话。"],
        ],
      },
      branching: {
        id: "branching",
        title: "模型分叉",
        description: "从同一检查点创建新运行并切换求解模型，在相同进度下对比后续执行路径。",
        details: [
          ["相同起点", "在新环境中继承该恢复点的执行历史与文件状态，沿用原任务与 Harness。"],
          ["独立运行", "以新锁定配置独立运行并保存轨迹与评分，原始记录完整保留。"],
        ],
      },
      replay: {
        id: "replay",
        title: "终端重放",
        description: "在全新初始环境中按顺序重放已记录的终端动作，检验过程可复现性。",
        details: [
          ["免模型复现", "从初始状态出发重演终端动作序列，无需再次调用求解模型。"],
          ["差异定位与重评", "追踪首次执行偏差，并可对重放生成的新交付物重新评分。"],
        ],
      },
      archive: {
        id: "archive",
        title: "证据归档",
        description: "每次运行完整保存锁定配置、归一化轨迹、产物快照与评分结论，便于回溯失败成因。",
        details: [
          ["全链路留档", "统一归档不同 Harness 的执行轨迹，并保留产物快照供离线重新评分。"],
          ["本地复查", "在 Viewer 中逐步检视工具调用与检查项，定位步数耗尽、回归等失败模式。"],
        ],
      },
      sharing: {
        id: "sharing",
        title: "Hub 托管与共享",
        description: "在开源 Hub 上发布基准、插件与 Agent 包，支持云沙箱托管评测与证据级榜单对比。",
        details: [
          ["版本与托管运行", "按版本复用数据集与配置，并通过后台 worker 在云沙箱中完成托管评测。"],
          ["可溯源榜单", "榜单分数直接关联底层单题证据，可下钻查看锁定配置、轨迹或生成只读快照链接。"],
        ],
      },
    } as Record<FeatureId, FeatureItem>,
    faq: {
      num: "04",
      title: "常见问题",
      items: [
        [
          "如何切换待评测的 Agent？",
          [
            "待测对象是由模型与 harness 构成的完整 Agent（如 pi、Codex、Claude Code、dsh 等）。框架与 dataset 均无需改动：安装对应插件并在 profiles.yaml 中切换绑定，同一份任务即可直接运行。",
            "内置 Agent 包可直接通过 --agent pi（配合可选 --model）调用，无需预先安装；自定义 Agent 包先执行 ageval agent install，再通过 --agent org/name@version 绑定。",
          ],
        ],
        [
          "长程任务中断之后如何按断点恢复运行？",
          [
            "使用 --resume，按最近断点恢复同一次运行。原环境仍可用则重连；环境丢失时重建并恢复检查点。已完成的步骤不会再次执行。",
            "运行结束后检查点默认删除。指定 --keep-recovery-state 可保留检查点：--fork 从同一进度更换求解模型并新开一次 Attempt，任务与 harness 不变；ageval replay 在干净环境中重放已记录的终端动作，--evaluate 对重放结果评分。",
          ],
        ],
        [
          "安装 CLI 后，如何让本机 Agent 自己跑评测？",
          [
            "执行 uv tool install ageval-cli 与 npx skills add ZJU-REAL/ageval。Skill 会指导 coding agent 调用 lock / run 命令及编写 dataset，从而自主设计或转换 benchmark 并完成评测。",
            "实际运行 coding agent 需要本机具备对应的 ACP 入口与凭据；仅执行 ageval lock 校验配置时则不需要。缺少依赖或凭据时会在预检阶段直接报错并给出安装提示。",
          ],
        ],
        [
          "如何运行 Hub 上的 dataset 并分享评测结果？",
          [
            "使用 ageval registry list 查看可见的 dataset，再执行 ageval run <org>/<name>@<version>（或指定本地 dataset 目录）。默认 profiles 使用 environment: docker，需确保本机 Docker 引擎已启动。",
            "dataset、插件、Agent 包与评测结果均可发布到 ageval Hub 供他人复现与对比；本机也可通过 ageval view 打开本地结果，或生成 /s/{token} 只读快照链接。",
          ],
        ],
        [
          "编写一份 dataset 需要准备哪些文件？",
          [
            "评测数据集的交付单位是 dataset：根目录包含 ageval.yaml，每个任务位于 tasks/<id>/ 下，包含 task.yaml、执行脚本 run.py、评分脚本 evaluator.py、输入数据 data/ 与参考材料 evaluation/。环境与角色配置写在外部 profiles.yaml 中。",
            "任务脚本负责业务交互循环与评分准则；配置锁定、环境生命周期、结果绑定与 finally 清理均由 ageval Core 管理。Python SDK 不决定 PASS，也不持有宿主明文凭据。",
          ],
        ],
        [
          "如何开发自定义环境或 Agent 插件？",
          [
            "通过编写 ageval.plugin/1 插件扩展环境或 executor 独占槽，无需 fork 框架源码。插件声明自身提供的槽位及通过 inject 依赖的服务能力，安装后即可在 profiles.yaml 中选用。",
            "若插件声明的能力依赖或模型契约不满足要求，ageval lock 会在运行前直接拦截。",
          ],
        ],
        [
          "切换本机、Docker 或云沙箱需要重写 dataset 吗？参考材料会暴露给待测 Agent 吗？",
          [
            "无需重写 dataset。在 profiles.yaml 中将 environment 切换为 local、docker 或 e2b / ssh / daytona，同一份任务即可在不同后端运行。",
            "参考材料（gold）存放在 tasks/<id>/evaluation/ 下，在 run 阶段不会挂载到待测 Agent 的工作区，仅在 solver 封存后的 evaluate 阶段上传至评分环境。",
          ],
        ],
      ] as readonly (readonly [string, readonly string[]])[],
    },
    backToTop: "返回顶部",
    footer: {
      copy: "ZJU-REAL",
      docs: "文档",
      hub: "Hub",
      repo: "GitHub",
    },
  },
  en: {
    metaTitle: "ageval · A composable and durable framework for evaluating long-running agents",
    metaDescription:
      "Decouple task scripts, harnesses, environments, and models via declarative plugins and preflight config locking. Paired activity logs and file snapshots support checkpoint recovery, model branching, and terminal replay.",
    skip: "Skip to content",
    navAria: "Page navigation",
    nav: {
      setup: "Setup",
      execution: "Execution",
      evidence: "Evidence",
      faq: "FAQ",
      docs: "Docs",
      hub: "Hub",
      repo: "GitHub",
      menu: "Menu",
      lang: "中文",
      themeToDark: "Switch to dark mode",
      themeToLight: "Switch to light mode",
    },
    hero: {
      titleLines: [
        "A Composable and Durable Framework",
        "for Evaluating Long-Running Agents",
      ] as readonly [string, string],
      highlights: ["Composable", "Durable"] as readonly [string, string],
      descLines: [
        "Decouple task scripts, harnesses, environments, and models via locked plugins.",
        "Paired activity logs and file snapshots support resume, model forks, and replay.",
      ] as readonly [string, string],
      repo: "Open repo",
      demo: "Watch demo",
      hub: "Go to Hub",
      docs: "Read the docs",
      demoAria:
        "Product demo: a composable and durable framework for evaluating long-running agents — swap harnesses via plugins and resume interrupted tasks from checkpoints",
      demoClose: "Close",
      startAria: "Get started",
      startTabs: ["Quick start", "From source"] as readonly [string, string],
      copyLabel: "Copy",
      copiedLabel: "Copied",
      readDoc: "Read doc",
    },
    carousel: {
      aria: "Evaluation capabilities",
      prev: "Previous",
      next: "Next",
      details: "Details",
      entries: [
        {
          id: "automation",
          name: "Long-running tasks",
          desc: "Orchestrate multi-turn workflows in Python scripts while activity logs record each step.",
        },
        {
          id: "recovery",
          name: "Checkpoint recovery",
          desc: "Restore the workspace at a checkpoint and continue from there.",
        },
        {
          id: "branching",
          name: "Model forks",
          desc: "Try two models from the same checkpoint and compare their paths.",
        },
        {
          id: "replay",
          name: "Terminal replay",
          desc: "Replay recorded actions in a fresh environment to locate differences.",
        },
        {
          id: "grading",
          name: "Independent grading",
          desc: "The evaluator inspects the submitted work after the run.",
        },
        {
          id: "config-lock",
          name: "Configuration lock",
          desc: "Resolve plugins and model parameters before the run.",
        },
        {
          id: "archive",
          name: "Evidence archive",
          desc: "Trace a verdict back to its configuration, actions and artifacts.",
        },
        {
          id: "sharing",
          name: "Hub & hosted runs",
          desc: "Share versioned benchmarks, run hosted cloud jobs, and trace leaderboard scores.",
        },
        {
          id: "plugins",
          name: "Agent plugins",
          desc: "Swap the harness or model without editing the task.",
        },
        {
          id: "environments",
          name: "Execution environments",
          desc: "Move a task from a local workspace to a container or remote host.",
        },
      ] as readonly CarouselEntry[],
    },
    chapters: [
      {
        id: "setup",
        num: "01",
        title: "Evaluation setup",
        cards: ["config-lock", "plugins", "environments", "grading"],
      },
      {
        id: "execution",
        num: "02",
        title: "Long-running execution",
        cards: ["automation", "recovery", "branching", "replay"],
      },
      {
        id: "evidence",
        num: "03",
        title: "Evidence and sharing",
        cards: ["archive", "sharing"],
      },
    ] as readonly ChapterDef[],
    features: {
      "config-lock": {
        id: "config-lock",
        title: "Configuration lock",
        description:
          "Statically validate plugin interfaces, environment capabilities, and model contracts before launch, then lock the resolved configuration.",
        details: [
          [
            "Preflight checks",
            "Verify plugin dependencies (inject) and model-parameter contracts before provisioning an environment.",
          ],
          [
            "Run comparison",
            "Store the locked configuration and digest for recovery checks and cross-run diffs across models, harnesses, and environments.",
          ],
        ],
      },
      plugins: {
        id: "plugins",
        title: "Agent switching",
        description:
          "Keep programmable task scripts and grading criteria fixed while comparing models and harnesses via declarative plugins.",
        details: [
          [
            "ACP & direct APIs",
            "Connect Pi, Codex, Claude Code, or OpenCode over ACP, or call models directly via HTTP.",
          ],
          [
            "Dedicated executors",
            "Run DSH, NOOA, mini-SWE-agent, Terminus2, and OpenHands through the same task interface.",
          ],
        ],
      },
      environments: {
        id: "environments",
        title: "Execution environments",
        description:
          "Environment plugins encapsulate backend transport so one dataset moves unchanged across local, container, and cloud sandboxes.",
        details: [
          ["Backends", "Choose local, Docker, E2B, Daytona, or SSH without editing task code."],
          [
            "Lifecycle",
            "The plugin handles workspace setup, file transfer, command execution, and unified cleanup on exit.",
          ],
        ],
      },
      grading: {
        id: "grading",
        title: "Independent grading",
        description:
          "Seal solver sessions once execution ends so an independent evaluator alone decides PASS or FAIL from workspace artifacts.",
        details: [
          [
            "Reference isolation",
            "Keep reference materials hidden during solving and load them only during grading, with optional isolated grading containers.",
          ],
          [
            "Grading rules",
            "Combine deterministic programmatic checks with an independently configured judge role.",
          ],
        ],
      },
      automation: {
        id: "automation",
        title: "Programmable tasks & long runs",
        description:
          "Orchestrate multi-turn and multi-role workflows in Python by abstract role, with built-in skills for benchmark authoring and durable activity logging.",
        details: [
          [
            "Scripts & skills",
            "Author decoupled task and grading scripts, and use companion skills to convert benchmarks and schedule runs.",
          ],
          [
            "Activity log",
            "Persist every invocation and outcome alongside file snapshots for long-running durability.",
          ],
        ],
      },
      recovery: {
        id: "recovery",
        title: "Checkpoint recovery",
        description:
          "Continue an interrupted long-running attempt from its latest paired activity log and file snapshot.",
        details: [
          [
            "Skip completed work",
            "Reuse recorded results under the original locked configuration instead of restarting from scratch.",
          ],
          [
            "Workspace & session",
            "Reconnect to a reusable environment or rebuild and restore both workspace files and session state.",
          ],
        ],
      },
      branching: {
        id: "branching",
        title: "Model forks",
        description:
          "Branch a new attempt from a saved recovery point under a different solver model to compare paths from identical progress.",
        details: [
          [
            "Shared starting point",
            "Inherit history and workspace state in an isolated environment while keeping the task and harness fixed.",
          ],
          [
            "Separate record",
            "Run under a new locked configuration and archive its trace and verdict alongside the untouched source attempt.",
          ],
        ],
      },
      replay: {
        id: "replay",
        title: "Terminal replay",
        description:
          "Replay recorded terminal actions sequentially in a clean initial environment to verify process reproducibility.",
        details: [
          ["Model-free replay", "Re-execute recorded actions from scratch without calling the solver model again."],
          [
            "Divergence & regrade",
            "Locate the first behavioral divergence and optionally grade the newly produced artifacts.",
          ],
        ],
      },
      archive: {
        id: "archive",
        title: "Evidence archive",
        description:
          "Archive locked configs, normalized trajectories, artifact snapshots, and grading outcomes to diagnose why runs fail.",
        details: [
          [
            "End-to-end records",
            "Normalize events from heterogeneous harnesses and retain artifact snapshots for offline regrading.",
          ],
          [
            "Local review",
            "Inspect tool calls and check results in the local Viewer to separate timeouts, regressions, and partial passes.",
          ],
        ],
      },
      sharing: {
        id: "sharing",
        title: "Hub & hosted evaluation",
        description:
          "Publish versioned datasets, plugins, and agent packages on the open-source Hub for cloud-sandbox runs and evidence-linked leaderboards.",
        details: [
          [
            "Hosted runs",
            "Reuse versioned benchmarks and execute full suites in cloud sandboxes through the shared Core engine.",
          ],
          [
            "Traceable leaderboards",
            "Drill from any leaderboard score straight into per-task locked configs, trajectories, or read-only snapshot links.",
          ],
        ],
      },
    } as Record<FeatureId, FeatureItem>,
    faq: {
      num: "04",
      title: "Frequently asked questions",
      items: [
        [
          "How do I switch the evaluated agent?",
          [
            "Ageval evaluates the combined agent system (Model + Harness, such as pi, Codex, Claude Code, or dsh) rather than a bare model ID. Install the corresponding plugin and update profiles.yaml to run the same dataset without modifying task code.",
            "Built-in Agent packages bind directly with --agent pi (and optional --model). Custom Agent packages install via ageval agent install and bind with --agent org/name@version.",
          ],
        ],
        [
          "How does an interrupted Attempt resume?",
          [
            "--resume restores the same Attempt from the latest checkpoint. Ageval reconnects when the original environment is still available, and otherwise recreates the environment and restores the checkpoint. Completed steps are not executed again.",
            "Checkpoints are removed after the Attempt settles. --keep-recovery-state retains them: --fork starts a new Attempt from the same step under another solver model, with the same task and harness; ageval replay re-executes the recorded terminal actions in a fresh environment, and --evaluate grades that result.",
          ],
        ],
        [
          "After installing the CLI, how does my coding agent run evaluations?",
          [
            "Run uv tool install ageval-cli and npx skills add ZJU-REAL/ageval. The skills teach your coding agent how to invoke lock / run and author datasets, allowing it to convert benchmarks and execute evaluations end to end.",
            "Live coding-agent runs require the corresponding ACP entry and credentials on the host, whereas ageval lock validates configuration without starting an agent. Missing extras or credentials fail preflight with an explicit install hint.",
          ],
        ],
        [
          "How do I run a dataset from Hub and share results?",
          [
            "Use ageval registry list to inspect available datasets, then run ageval run <org>/<name>@<version> (or pass a local dataset root). Default profiles use environment: docker, which requires a running Docker engine.",
            "Publish datasets, plugins, Agent packages, and suite results to ageval Hub for reproducible comparison, inspect runs locally with ageval view, or generate a read-only /s/{token} snapshot link.",
          ],
        ],
        [
          "What files belong in a dataset?",
          [
            "A dataset is the standard delivery unit: ageval.yaml sits at the root, and each task lives under tasks/<id>/ with task.yaml, interaction logic in run.py, grading logic in evaluator.py, input files in data/, and reference materials in evaluation/. Environment and role bindings stay external in profiles.yaml.",
            "Task scripts own the interaction loop and grading criteria, while ageval Core manages configuration locking, environment provisioning, verdict binding, and finally cleanup. The Python SDK never decides PASS or holds plaintext host secrets.",
          ],
        ],
        [
          "How do I author a custom environment or agent plugin?",
          [
            "Create an ageval.plugin/1 package that implements the environment or executor exclusive slot and declares its required service capabilities via inject. Once installed, select it in profiles.yaml without forking ageval.",
            "If declared capability dependencies or model parameters are unsatisfied, ageval lock fails fast before execution starts.",
          ],
        ],
        [
          "Do I need to rewrite the dataset to switch among host, Docker, and cloud sandboxes? Can the solver see reference materials?",
          [
            "No rewrite is needed. Switch environment in profiles.yaml among local, docker, e2b, ssh, or daytona to run the same task across backends.",
            "Reference materials (gold) live under tasks/<id>/evaluation/, remain unmounted during the run phase, and are uploaded to the scoring environment only when evaluate begins.",
          ],
        ],
      ] as readonly (readonly [string, readonly string[]])[],
    },
    backToTop: "Back to top",
    footer: {
      copy: "ZJU-REAL",
      docs: "Docs",
      hub: "Hub",
      repo: "GitHub",
    },
  },
} as const;

export type LandingCopy = (typeof landingCopy)[SiteLocale];
