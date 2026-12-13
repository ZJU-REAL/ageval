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
    metaTitle: "ageval · 可配置可插拔的智能体评测统一框架",
    metaDescription:
      "通过插件组合智能体与运行环境，用活动日志与检查点保存进度。长程任务中断后，可从断点恢复评测，或从同一进度更换模型、重放终端操作。",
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
      titleLines: ["可配置可插拔的", "智能体评测统一框架"] as readonly [string, string],
      highlights: ["可配置", "可插拔"] as readonly [string, string],
      descLines: [
        "通过插件组合智能体与运行环境，用活动日志与检查点保存进度。",
        "长程任务中断后，可从断点恢复评测。",
      ] as readonly [string, string],
      repo: "打开仓库",
      demo: "查看演示",
      hub: "前往 Hub",
      docs: "阅读文档",
      demoAria:
        "产品演示视频：可配置可插拔的智能体评测，切换待评测 Agent，中断之后按断点恢复运行",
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
          desc: "活动日志逐步记录智能体的操作和结果，保留完整的执行轨迹。",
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
          name: "数据集复用",
          desc: "固定任务输入与评分规则，在不同配置下复用同一份数据集。",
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
        description: "每次评测都保留实际生效的配置，包括插件提供的默认值。",
        details: [
          ["启动校验", "在首个任务启动前检查插件依赖，拦截不兼容的模型参数。"],
          ["配置比对", "比对两次评测的锁文件，定位模型、Harness 或运行环境的差异。"],
        ],
      },
      plugins: {
        id: "plugins",
        title: "智能体切换",
        description: "在同一套任务与评分规则下，比较不同模型和 Harness 的组合。",
        details: [
          ["内置接入", "通过 ACP 使用 Pi、Codex、Claude Code 或 OpenCode。"],
          ["插件扩展", "DSH、NOOA 和 mini-SWE-agent 共用相同的任务接口。"],
        ],
      },
      environments: {
        id: "environments",
        title: "运行环境",
        description: "一份数据集可在本机、容器和远程环境间迁移。",
        details: [
          ["环境选择", "按任务需要选择本机、Docker、E2B、Daytona 或 SSH。"],
          ["生命周期", "环境插件负责准备工作区、传输文件与回收资源。"],
        ],
      },
      grading: {
        id: "grading",
        title: "独立评分",
        description: "智能体提交交付物，由独立评分器判定任务是否通过。",
        details: [
          ["参考答案隔离", "求解阶段结束后，评分器才会收到参考答案。"],
          ["评分规则", "任务作者可在评分器中执行确定性检查，或调用裁判模型评审交付物。"],
        ],
      },
      automation: {
        id: "automation",
        title: "长程任务与自动评测",
        description:
          "编程智能体通过内置技能自动执行评测。活动日志逐步保存长程任务中的操作与结果。",
        details: [
          ["基准编写", "定义数据集，编排角色交互并编写独立评分逻辑。"],
          ["批量执行", "校验配置、调度任务，并结合执行轨迹分析结果。"],
        ],
      },
      recovery: {
        id: "recovery",
        title: "断点恢复",
        description: "长程任务中断后，从最近一次保存的进度继续。",
        details: [
          ["活动日志", "记录已完成的操作和结果，恢复时跳过已完成的步骤。"],
          ["工作区快照", "优先重连原环境，环境丢失时通过检查点还原工作区。"],
        ],
      },
      branching: {
        id: "branching",
        title: "模型分叉",
        description: "从保留的检查点切换求解模型，比较后续执行路径。",
        details: [
          ["相同起点", "在新环境中恢复工作区快照，沿用原任务与 Harness。"],
          ["独立运行", "分叉后的轨迹与评分单独保存，原始记录完整保留。"],
        ],
      },
      replay: {
        id: "replay",
        title: "终端重放",
        description: "在全新环境中，按顺序重放已记录的终端操作。",
        details: [
          ["操作复现", "从初始状态开始，无需再次调用求解模型。"],
          ["差异定位", "追踪首次执行偏差，并可对重放后的交付物重新评分。"],
        ],
      },
      archive: {
        id: "archive",
        title: "证据归档",
        description: "从单次评测的评分结论，回溯智能体执行过的操作和生成的文件。",
        details: [
          ["逐次留档", "每次尝试单独保存锁定配置、执行轨迹和评分结果。"],
          ["本地复查", "在 Viewer 中逐步查看工具调用，对照中间输出与最终交付物。"],
        ],
      },
      sharing: {
        id: "sharing",
        title: "数据集复用与共享",
        description: "在 Hub 共享评测基准，团队成员可换用自己的智能体复现实验。",
        details: [
          ["版本管理", "按版本发布数据集、插件和智能体包，方便协作者选取相同版本。"],
          ["结果对比", "固定任务输入与评分规则，共享并比较不同 Harness 的评测结果。"],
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
    metaTitle: "ageval · Configurable and pluggable agent evaluation framework",
    metaDescription:
      "Combine agents and environments through plugins. Activity logs and checkpoints let long-running tasks resume after an interruption, fork with another model, or replay terminal actions.",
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
      titleLines: ["Configurable and pluggable", "agent evaluation framework"] as readonly [
        string,
        string,
      ],
      highlights: ["Configurable", "pluggable"] as readonly [string, string],
      descLines: [
        "Combine agents and environments through plugins. Activity logs and checkpoints let long-running tasks resume after an interruption.",
        "",
      ] as readonly [string, string],
      repo: "Open repo",
      demo: "Watch demo",
      hub: "Go to Hub",
      docs: "Read the docs",
      demoAria:
        "Product demo: a configurable, pluggable agent evaluation framework — swap the agent under test, and resume an interrupted Attempt from its checkpoint",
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
          desc: "Follow an agent across a long run with a record of every action.",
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
          name: "Reusable datasets",
          desc: "Keep the same task inputs and grading rules across experiments.",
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
          "Each run keeps the exact configuration it used, including defaults supplied by plugins.",
        details: [
          [
            "Preflight checks",
            "Check plugin dependencies and reject incompatible model parameters before the first task starts.",
          ],
          [
            "Run comparison",
            "Compare lock files to see which model, harness or environment changed between runs.",
          ],
        ],
      },
      plugins: {
        id: "plugins",
        title: "Agent switching",
        description: "Compare different harnesses and models on the same tasks.",
        details: [
          ["Built in", "Use Pi, Codex, Claude Code or OpenCode through ACP."],
          ["Plugins", "Run DSH, NOOA or mini-SWE-agent without changing task code."],
        ],
      },
      environments: {
        id: "environments",
        title: "Execution environments",
        description: "Move a dataset between local, container and remote backends.",
        details: [
          ["Backends", "Choose a local directory, Docker, E2B, Daytona or SSH."],
          ["Lifecycle", "The plugin prepares the workspace, moves files and releases resources."],
        ],
      },
      grading: {
        id: "grading",
        title: "Independent grading",
        description: "The agent submits its work. The evaluator alone decides whether it passes.",
        details: [
          [
            "Reference isolation",
            "The evaluator receives reference material only after the agent finishes.",
          ],
          [
            "Grading rules",
            "Task authors can run deterministic checks or call a judge model from the evaluator.",
          ],
        ],
      },
      automation: {
        id: "automation",
        title: "Long-running tasks",
        description:
          "Agents use ageval skills to run benchmarks. The activity log keeps a record of each action and its result.",
        details: [
          ["Authoring", "Define datasets, implement task interactions and write evaluators."],
          ["Execution", "Check configurations, schedule runs and analyze the resulting traces."],
        ],
      },
      recovery: {
        id: "recovery",
        title: "Checkpoint recovery",
        description: "Continue an interrupted attempt from its last saved state.",
        details: [
          ["Activity log", "Reuse recorded results for steps that already completed."],
          ["Workspace", "Reconnect to the original environment or rebuild it from a checkpoint."],
        ],
      },
      branching: {
        id: "branching",
        title: "Model forks",
        description: "Try a different solver model from the same intermediate state.",
        details: [
          [
            "Fixed context",
            "Restore the workspace in a new environment with the same task and harness.",
          ],
          ["Separate run", "Start a new attempt and preserve the original trace and verdict."],
        ],
      },
      replay: {
        id: "replay",
        title: "Terminal replay",
        description: "Reproduce recorded terminal actions in a fresh environment.",
        details: [
          ["Replay", "Start from the initial state without calling the solver model again."],
          [
            "Verification",
            "Locate the first divergence and optionally grade the new artifacts.",
          ],
        ],
      },
      archive: {
        id: "archive",
        title: "Evidence archive",
        description: "Trace a verdict back to the actions and files that produced it.",
        details: [
          [
            "Per-attempt records",
            "Each attempt keeps its configuration, trajectory and grading result together.",
          ],
          [
            "Local review",
            "Open the Viewer to inspect tool calls and compare their outputs with the final submission.",
          ],
        ],
      },
      sharing: {
        id: "sharing",
        title: "Dataset reuse through the Hub",
        description:
          "Share a benchmark through the Hub so teammates can rerun it with a different agent.",
        details: [
          ["Versioned resources", "Publish specific versions of datasets, plugins and agent packages."],
          [
            "Comparable results",
            "Keep task inputs and grading rules fixed when sharing results from different harnesses.",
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
            "ageval evaluates the combined agent system (Model + Harness, such as pi, Codex, Claude Code, or dsh) rather than a bare model ID. Install the corresponding plugin and update profiles.yaml to run the same dataset without modifying task code.",
            "Built-in Agent packages bind directly with --agent pi (and optional --model). Custom Agent packages install via ageval agent install and bind with --agent org/name@version.",
          ],
        ],
        [
          "How does an interrupted Attempt resume?",
          [
            "--resume restores the same Attempt from the latest checkpoint. ageval reconnects when the original environment is still available, and otherwise recreates the environment and restores the checkpoint. Completed steps are not executed again.",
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
