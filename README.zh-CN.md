<div align="center">

![Ageval：可组合、持久化的长程智能体评测框架](assets/hero.zh-CN-dark.png#gh-dark-mode-only)
![Ageval：可组合、持久化的长程智能体评测框架](assets/hero.zh-CN.png#gh-light-mode-only)

# ageval

[English](README.md) · **简体中文** · [官网](https://zju-real.github.io/ageval/zh-CN/) · [文档](https://zju-real.github.io/ageval/zh-CN/docs/) · [安装](#快速开始)

<br/>

<a href="https://arxiv.org/abs/2612.28044"><img alt="arXiv:2612.28044" src="https://img.shields.io/badge/arXiv-2612.28044-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=20242D"></a>
<a href="https://huggingface.co/papers/2612.28044"><img alt="Hugging Face Papers" src="https://img.shields.io/badge/Hugging%20Face-Papers-FFD21E?style=for-the-badge&logo=huggingface&logoColor=FFD21E&labelColor=20242D"></a>
<a href="https://github.com/ZJU-REAL/ageval/releases"><img alt="release" src="https://img.shields.io/github/v/release/ZJU-REAL/ageval?style=for-the-badge&logo=github&color=1B54E8&labelColor=20242D"></a>
<a href="https://github.com/ZJU-REAL/ageval/blob/main/LICENSE"><img alt="license" src="https://img.shields.io/github/license/ZJU-REAL/ageval?style=for-the-badge&logo=opensourceinitiative&logoColor=white&color=34D399&labelColor=20242D"></a>
<a href="https://youtu.be/tdUOzvXwLx0"><img alt="demo" src="https://img.shields.io/badge/demo-YouTube-FF0000?style=for-the-badge&logo=youtube&logoColor=white&labelColor=20242D"></a>

</div>

**Ageval** 是一个面向长程智能体评测的开源框架。写好一套任务脚本和评分脚本，即可围绕两大核心能力跨模型、跨智能体框架（Harness）和跨环境开展评测：

- [**可组合评测**](#可组合评测) — 通过声明式插件独立切换 Harness、模型与执行环境，在启动前完成兼容性校验并锁定配置。
- [**持久化执行**](#持久化执行) — 将活动日志与工作区快照配对保存，支持中断恢复、同进度换模型分叉，以及重放已记录操作以定位首处差异。

<p align="center">
  <img src="assets/framework.png" alt="Ageval 架构图，展示任务脚本、可组合插件、执行环境与持久化 Attempt 状态" width="100%">
  <br>
  <em>CLI 与 Hub 共用同一套运行时：准备环境、执行任务、独立评分、归档证据，并在退出时清理资源。</em>
</p>

https://github.com/user-attachments/assets/bb3d0bc7-d70b-4a3d-9aad-d80436e16147

## 快速开始

安装 CLI（`e2b`、`all` 等可选依赖见[安装指南](https://zju-real.github.io/ageval/zh-CN/docs/getting-started/install/)）：

```bash
uv tool install ageval-cli
ageval -V
```

直接从 [ageval Hub](https://ageval.zjureal.com) 运行数据集并在本地查看结果（详见[首次运行](https://zju-real.github.io/ageval/zh-CN/docs/getting-started/first-run/)）：

```bash
ageval registry list
ageval run official/minimal-demo@0.1.3 --task terminal-jsonl-agg
ageval view official/minimal-demo@0.1.3 --no-browser
```

为本机编程智能体安装配套 skills，辅助编写或转换基准并端到端执行评测：

```bash
npx skills add ZJU-REAL/ageval
```

<details>
<summary>从源码开发</summary>

```bash
git clone https://github.com/ZJU-REAL/ageval.git
cd ageval
uv sync --frozen --all-packages
uv run ageval run examples/datasets/minimal-demo --task terminal-jsonl-agg
```

仓库目录结构与本地校验命令见[贡献与代码地图](https://zju-real.github.io/ageval/zh-CN/docs/contribute/contributing/)。

</details>

## 可组合评测

保持任务脚本和评分脚本不变，一次只切换一个评测条件。启动环境前，`ageval lock` 会校验插件能力依赖与模型参数契约并写入 `lock.json`（密钥仅保存环境变量名引用）。详见[切换 Agent 与模型](https://zju-real.github.io/ageval/zh-CN/docs/run/switch-agent/)和[配置字段参考](https://zju-real.github.io/ageval/zh-CN/docs/reference/config-fields/)。

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/task.svg" width="90" alt=""><br><strong>用脚本编排任务</strong></p>
      在 <code>run.py</code> 中按抽象角色编排多轮与多智能体交互（例如一个编写补丁、另一个负责审查），也可借助 CLI 与 skills 转换已有基准。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/author/tutorial/">编写教程</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/author/write-run/">编写 <code>run.py</code></a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/agents/multi-agent/">多智能体</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/plugins.svg" width="90" alt=""><br><strong>独立切换评测组件</strong></p>
      通过 <code>profiles.yaml</code> 或 <code>--agent</code> / <code>--model</code> 切换 Harness、模型与环境，无需改动任务代码；并可在生命周期钩子中串联扩展安装技能或统一轨迹。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/plugins/">插件</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/agents/acp-profiles/">ACP 配置</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/agents/environments/">执行环境</a>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/grading.svg" width="90" alt=""><br><strong>独立评分</strong></p>
      仅由 <code>evaluator.py</code> 判定 <code>PASS</code> 或 <code>FAIL</code>。参考材料在求解会话封存后才可见，支持确定性脚本检查、独立评审智能体或二者结合。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/author/write-evaluator/">编写评分器</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/reference/results-and-pass/">PASS 边界</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/hub.svg" width="90" alt=""><br><strong>在 Hub 共享与复用</strong></p>
      在 <a href="https://ageval.zjureal.com">ageval Hub</a> 发布与拉取带版本的数据集、Agent 包与插件，支持云端托管运行、排行榜对比并下钻查看单题执行轨迹。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/share/hub/">Hub</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/share/hosted/">托管任务</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/share/registry/">Registry</a>
    </td>
  </tr>
</table>

<details>
<summary>支持的 Harness 与执行环境</summary>

Pi、Codex、Claude Code 和 OpenCode 可通过 [ACP](https://agentclientprotocol.com) 接入（[ACP 配置](https://zju-real.github.io/ageval/zh-CN/docs/agents/acp-profiles/)）。专用执行器插件覆盖 [NOOA](https://github.com/NVIDIA-NeMo/labs-OO-Agents)、[DSH](https://github.com/deepseek-ai/deepseek-harness)、[mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent)、Terminus 2 与 [OpenHands](https://docs.openhands.dev/sdk)（[插件文档](https://zju-real.github.io/ageval/zh-CN/docs/run/plugins/)）。可按执行器要求选择本地工作区、Docker、E2B、Daytona 或 SSH（[执行环境](https://zju-real.github.io/ageval/zh-CN/docs/agents/environments/)）。

</details>

## 持久化执行

一次单任务运行称为 **Attempt**。Ageval 先落盘工作区快照，再把引用该快照的完成记录追加进活动日志，确保日志前缀与文件快照始终构成一致的恢复点。在[长程任务恢复实验](https://ageval.zjureal.com/datasets/official%2Flong-horizon-recovery)（45 组配对试验，在 80% 进度处中断）中，相比从头重跑，恢复执行节省了 **42.8% 的 token** 和 **32.0% 的实际运行时间**。

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/resume.svg" width="90" alt=""><br><strong>中断后继续运行</strong></p>
      用 <code>--resume</code> 续跑中断的 Attempt（或用 <code>--resume-suite</code> 续跑未完成的 suite）。Ageval 会重连原环境或从检查点恢复工作区，并复用已完成的调用结果。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/single-task/">运行单任务</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/suite/">运行数据集</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/fork.svg" width="90" alt=""><br><strong>同进度换模型分叉</strong></p>
      用 <code>--fork</code> 从保留的检查点新开一次 Attempt，让另一个模型在相同 Harness、会话历史与工作区文件上继续执行，原始运行保持不变。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/single-task/">运行单任务</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/reference/cli/">CLI 参考</a>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/replay.svg" width="90" alt=""><br><strong>重放操作，定位差异</strong></p>
      用 <code>ageval replay</code> 在干净环境中按序重放已记录的终端命令或 MCP 工具调用，逐步比对输出而无需再次调用求解模型；加上 <code>--evaluate</code> 可对新产物评分。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/single-task/">运行单任务</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/reference/cli/">CLI 参考</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/viewer.svg" width="90" alt=""><br><strong>从证据追溯与重评</strong></p>
      用 <code>ageval view</code> 核查锁定配置、工具调用与产物；更新评分逻辑后，用 <code>ageval results regrade</code> 对已保存产物重新评分，无需重跑求解过程。<br><br>
      <a href="https://zju-real.github.io/ageval/zh-CN/docs/run/local-viewer/">本地查看器</a> · <a href="https://zju-real.github.io/ageval/zh-CN/docs/reference/results-and-pass/">证据与重评</a>
    </td>
  </tr>
</table>

```bash
# 中断后恢复单次 Attempt 或未完成的 suite
ageval run <dataset> --task <id> --resume <attempt_id>
ageval run <dataset> --resume-suite <suite_run_id>

# 运行结束时保留恢复数据，供后续分叉或回放使用
ageval run <dataset> --task <id> --keep-recovery-state
ageval checkpoints <dataset> --run <attempt_id>
ageval run <dataset> --task <id> --fork <attempt_id> --checkpoint <seq> --model <model_id>
ageval replay <dataset> --run <attempt_id> --evaluate
```

## 截图

<p align="center"><img src="assets/demo/leaderboard.webp" alt="Hub Leaderboard：不同 Agent 与模型下的评测成绩" width="100%"></p>
<p align="center">Leaderboard：不同 Agent 与模型下的评测成绩</p>

<p align="center"><img src="assets/demo/viewer-trajectory.webp" alt="本地查看器：回放轨迹中的工具调用" width="100%"></p>
<p align="center">轨迹：在本地查看器中检查工具调用</p>

<details>
<summary>更多截图</summary>
<br/>

<p align="center"><img src="assets/demo/agents.webp" alt="Agent：Hub 上可拉取的 Agent 包" width="90%"></p>
<p align="center">Agent：Hub 上可拉取的 Agent 包</p>

<p align="center"><img src="assets/demo/plugins-marketplace.webp" alt="插件市场：环境与 Agent 运行时插件" width="90%"></p>
<p align="center">插件市场：环境与 Agent 运行时插件</p>

<p align="center"><img src="assets/demo/leaderboard-pareto.webp" alt="Pareto：通过率相对成本" width="90%"></p>
<p align="center">Pareto：通过率相对整套运行成本</p>

<p align="center"><img src="assets/demo/leaderboard-waffle.webp" alt="Waffle：按任务对比各模型的试验结果" width="90%"></p>
<p align="center">Waffle：按任务对比各模型的试验结果</p>

<p align="center"><img src="assets/demo/viewer-checks.webp" alt="Verifier：确定性脚本 checks" width="90%"></p>
<p align="center">Verifier：确定性脚本 checks</p>

</details>

## 文档

完整文档见 [ageval 文档站](https://zju-real.github.io/ageval/zh-CN/docs/)）。

| 主题 | 文档 |
| --- | --- |
| 安装与上手 | [安装](https://zju-real.github.io/ageval/zh-CN/docs/getting-started/install/) · [首次运行](https://zju-real.github.io/ageval/zh-CN/docs/getting-started/first-run/) |
| 编写数据集 | [教程](https://zju-real.github.io/ageval/zh-CN/docs/author/tutorial/) · [目录规范](https://zju-real.github.io/ageval/zh-CN/docs/author/package-layout/) · [编写 `run.py`](https://zju-real.github.io/ageval/zh-CN/docs/author/write-run/) · [编写评分器](https://zju-real.github.io/ageval/zh-CN/docs/author/write-evaluator/) |
| 插件、Agent 与环境 | [切换 Agent 与模型](https://zju-real.github.io/ageval/zh-CN/docs/run/switch-agent/) · [插件](https://zju-real.github.io/ageval/zh-CN/docs/run/plugins/) · [ACP 配置](https://zju-real.github.io/ageval/zh-CN/docs/agents/acp-profiles/) · [执行环境](https://zju-real.github.io/ageval/zh-CN/docs/agents/environments/) |
| 持久化运行与参考 | [运行单任务](https://zju-real.github.io/ageval/zh-CN/docs/run/single-task/) · [运行数据集](https://zju-real.github.io/ageval/zh-CN/docs/run/suite/) · [CLI 参考](https://zju-real.github.io/ageval/zh-CN/docs/reference/cli/) · [配置字段](https://zju-real.github.io/ageval/zh-CN/docs/reference/config-fields/) · [结果与 PASS](https://zju-real.github.io/ageval/zh-CN/docs/reference/results-and-pass/) |
| Viewer、Hub 与托管运行 | [本地查看器](https://zju-real.github.io/ageval/zh-CN/docs/run/local-viewer/) · [Hub](https://zju-real.github.io/ageval/zh-CN/docs/share/hub/) · [托管任务](https://zju-real.github.io/ageval/zh-CN/docs/share/hosted/) · [Registry](https://zju-real.github.io/ageval/zh-CN/docs/share/registry/) |
| 代码与贡献 | [贡献与代码地图](https://zju-real.github.io/ageval/zh-CN/docs/contribute/contributing/) · [`examples/README.md`](examples/README.md) · [`ARCHITECTURE.md`](ARCHITECTURE.md) · [`AGENTS.md`](AGENTS.md) |

## 引用

如果你在研究中使用了 ageval，欢迎引用我们的[预印本](https://arxiv.org/abs/2612.28044)。

```bibtex
@misc{zhuo2026agevalcomposabledurableframework,
  title={Ageval: Composable and Durable Framework for Evaluating Long-Running Agents},
  author={Junhao Zhuo and Yuchen Yan and Luhao Zhu and Xinyin Ma and Kaitao Song and Xudong Cai and Xinyu Dong and Weiming Lu and Jun Xiao and Yueting Zhuang and Yongliang Shen},
  year={2026},
  eprint={2612.28044},
  archivePrefix={arXiv},
  primaryClass={cs.AI},
  url={https://arxiv.org/abs/2612.28044},
}
```
