<div align="center">

![Ageval: A Composable & Durable Framework for Long-Running Agent Eval](assets/hero-dark.png#gh-dark-mode-only)
![Ageval: A Composable & Durable Framework for Long-Running Agent Eval](assets/hero.png#gh-light-mode-only)

# ageval

**English** · [简体中文](README.zh-CN.md) · [Website](https://zju-real.github.io/ageval/en/) · [Docs](https://zju-real.github.io/ageval/en/docs/) · [Install](#getting-started)

<br/>

<a href="https://arxiv.org/abs/2612.28044"><img alt="arXiv:2612.28044" src="https://img.shields.io/badge/arXiv-2612.28044-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white&labelColor=20242D"></a>
<a href="https://huggingface.co/papers/2612.28044"><img alt="Hugging Face Papers" src="https://img.shields.io/badge/Hugging%20Face-Papers-FFD21E?style=for-the-badge&logo=huggingface&logoColor=FFD21E&labelColor=20242D"></a>
<a href="https://github.com/ZJU-REAL/ageval/releases"><img alt="release" src="https://img.shields.io/github/v/release/ZJU-REAL/ageval?style=for-the-badge&logo=github&color=1B54E8&labelColor=20242D"></a>
<a href="https://github.com/ZJU-REAL/ageval/blob/main/LICENSE"><img alt="license" src="https://img.shields.io/github/license/ZJU-REAL/ageval?style=for-the-badge&logo=opensourceinitiative&logoColor=white&color=34D399&labelColor=20242D"></a>
<a href="https://youtu.be/tdUOzvXwLx0"><img alt="demo" src="https://img.shields.io/badge/demo-YouTube-FF0000?style=for-the-badge&logo=youtube&logoColor=white&labelColor=20242D"></a>

</div>

**Ageval** is an open-source framework for evaluating long-running agents. Write the task and grading scripts once, then evaluate across models, harnesses, and environments with two core capabilities:

- [**Composable evaluation**](#composable-evaluation) — swap harnesses, models, and environments through declarative plugins while Ageval checks compatibility and locks the configuration before launch.
- [**Durable execution**](#durable-execution) — pair the activity log with workspace snapshots so you can resume interrupted runs, fork a checkpoint under another model, or replay recorded actions to find the first difference.

<p align="center">
  <img src="assets/framework.png" alt="Ageval architecture showing task scripts, composable plugins, environments, and durable Attempt state" width="100%">
  <br>
  <em>The CLI and Hub share one runtime: prepare the environment, run the task, grade independently, record evidence, and clean up.</em>
</p>

https://github.com/user-attachments/assets/bb3d0bc7-d70b-4a3d-9aad-d80436e16147

## Getting started

Install the CLI (see [Install](https://zju-real.github.io/ageval/en/docs/getting-started/install/) for optional extras such as `e2b` or `all`):

```bash
uv tool install ageval-cli
ageval -V
```

Run a dataset directly from [ageval Hub](https://ageval.zjureal.com) and inspect the results locally (see [First run](https://zju-real.github.io/ageval/en/docs/getting-started/first-run/)):

```bash
ageval registry list
ageval run official/minimal-demo@0.1.3 --task terminal-jsonl-agg
ageval view official/minimal-demo@0.1.3 --no-browser
```

Install companion skills so your local coding agent can author or convert benchmarks and run evaluations end to end:

```bash
npx skills add ZJU-REAL/ageval
```

<details>
<summary>Develop from source</summary>

```bash
git clone https://github.com/ZJU-REAL/ageval.git
cd ageval
uv sync --frozen --all-packages
uv run ageval run examples/datasets/minimal-demo --task terminal-jsonl-agg
```

See [Contributing and codebase map](https://zju-real.github.io/ageval/en/docs/contribute/contributing/) for repo layout and verification commands.

</details>

## Composable evaluation

Keep your task and grading scripts fixed while changing one runtime variable at a time. Before provisioning an environment, `ageval lock` validates plugin capabilities and model contracts and writes `lock.json` (credentials stay as environment variable references). See [Switch agent and model](https://zju-real.github.io/ageval/en/docs/run/switch-agent/) and [Config field reference](https://zju-real.github.io/ageval/en/docs/reference/config-fields/).

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/task.svg" width="90" alt=""><br><strong>Write the task once</strong></p>
      Orchestrate multi-turn and multi-role workflows in <code>run.py</code> by abstract role—for example, one agent writes a patch and another reviews it. Use CLI skills to convert existing benchmarks.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/author/tutorial/">Authoring tutorial</a> · <a href="https://zju-real.github.io/ageval/en/docs/author/write-run/">Write <code>run.py</code></a> · <a href="https://zju-real.github.io/ageval/en/docs/agents/multi-agent/">Multi-agent</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/plugins.svg" width="90" alt=""><br><strong>Swap components independently</strong></p>
      Select a harness, model, and environment in <code>profiles.yaml</code> or via <code>--agent</code> / <code>--model</code> without touching task code. Chain extensions to install skills or normalize traces.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/run/plugins/">Plugins</a> · <a href="https://zju-real.github.io/ageval/en/docs/agents/acp-profiles/">ACP profiles</a> · <a href="https://zju-real.github.io/ageval/en/docs/agents/environments/">Environments</a>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/grading.svg" width="90" alt=""><br><strong>Grade independently</strong></p>
      Only <code>evaluator.py</code> decides <code>PASS</code> or <code>FAIL</code>. Reference files become visible only after solver sessions close. Use scripted checks, a separate judge role, or both.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/author/write-evaluator/">Write an evaluator</a> · <a href="https://zju-real.github.io/ageval/en/docs/reference/results-and-pass/">PASS boundaries</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/hub.svg" width="90" alt=""><br><strong>Share &amp; reuse on Hub</strong></p>
      Publish and pull versioned datasets, agent packages, and plugins on <a href="https://ageval.zjureal.com">ageval Hub</a>. Run hosted cloud evaluations, compare leaderboards, and drill down to any trajectory.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/share/hub/">Hub</a> · <a href="https://zju-real.github.io/ageval/en/docs/share/hosted/">Hosted jobs</a> · <a href="https://zju-real.github.io/ageval/en/docs/share/registry/">Registry</a>
    </td>
  </tr>
</table>

<details>
<summary>Supported harnesses and environments</summary>

Connect Pi, Codex, Claude Code, or OpenCode over [ACP](https://agentclientprotocol.com) ([ACP profiles](https://zju-real.github.io/ageval/en/docs/agents/acp-profiles/)). Dedicated executor plugins cover [NOOA](https://github.com/NVIDIA-NeMo/labs-OO-Agents), [DSH](https://github.com/deepseek-ai/deepseek-harness), [mini-SWE-agent](https://github.com/SWE-agent/mini-swe-agent), Terminus 2, and [OpenHands](https://docs.openhands.dev/sdk) ([Plugins](https://zju-real.github.io/ageval/en/docs/run/plugins/)). Choose local, Docker, E2B, Daytona, or SSH workspaces to match the executor's capabilities ([Environments](https://zju-real.github.io/ageval/en/docs/agents/environments/)).

</details>

## Durable execution

A single task run is an **Attempt**. Ageval saves a workspace snapshot before appending the completion record that references it, so the activity-log prefix and snapshot always form a consistent recovery point. In the [long-running recovery experiment](https://ageval.zjureal.com/datasets/official%2Flong-horizon-recovery) (45 paired trials interrupted at 80% progress), resuming used **42.8% fewer tokens** and **32.0% less wall-clock time** than restarting from scratch.

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/resume.svg" width="90" alt=""><br><strong>Resume after an interruption</strong></p>
      Continue an interrupted Attempt with <code>--resume</code> (or an unfinished suite with <code>--resume-suite</code>). Ageval reconnects or restores the workspace from its checkpoint and reuses completed call results.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/run/single-task/">Run a single task</a> · <a href="https://zju-real.github.io/ageval/en/docs/run/suite/">Run a suite</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/fork.svg" width="90" alt=""><br><strong>Fork under another model</strong></p>
      Start a new Attempt from a retained checkpoint with <code>--fork</code> so another model continues from the exact same session history and files under the same harness, without mutating the original run.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/run/single-task/">Run a single task</a> · <a href="https://zju-real.github.io/ageval/en/docs/reference/cli/">CLI reference</a>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/replay.svg" width="90" alt=""><br><strong>Replay to find the first difference</strong></p>
      Run <code>ageval replay</code> to execute recorded terminal commands or MCP tool calls in a clean environment and compare outputs step by step, without calling the solver model. Add <code>--evaluate</code> to grade the new artifacts.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/run/single-task/">Run a single task</a> · <a href="https://zju-real.github.io/ageval/en/docs/reference/cli/">CLI reference</a>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="assets/features/viewer.svg" width="90" alt=""><br><strong>Trace &amp; regrade from evidence</strong></p>
      Open <code>ageval view</code> to inspect the locked configuration, tool calls, and artifacts. After updating grading logic, run <code>ageval results regrade</code> on saved artifacts without rerunning the solver.<br><br>
      <a href="https://zju-real.github.io/ageval/en/docs/run/local-viewer/">Local viewer</a> · <a href="https://zju-real.github.io/ageval/en/docs/reference/results-and-pass/">Evidence &amp; regrade</a>
    </td>
  </tr>
</table>

```bash
# resume an interrupted Attempt or an unfinished suite
ageval run <dataset> --task <id> --resume <attempt_id>
ageval run <dataset> --resume-suite <suite_run_id>

# keep recovery state on a finished run, then fork from a checkpoint or replay actions
ageval run <dataset> --task <id> --keep-recovery-state
ageval checkpoints <dataset> --run <attempt_id>
ageval run <dataset> --task <id> --fork <attempt_id> --checkpoint <seq> --model <model_id>
ageval replay <dataset> --run <attempt_id> --evaluate
```

## Screenshots

<p align="center"><img src="assets/demo/leaderboard.webp" alt="Hub leaderboard: scores by Agent and model" width="100%"></p>
<p align="center">Leaderboard: scores by Agent and model</p>

<p align="center"><img src="assets/demo/viewer-trajectory.webp" alt="Local viewer: replay tool calls in a trajectory" width="100%"></p>
<p align="center">Trajectory: inspect tool calls in the local viewer</p>

<details>
<summary>More screenshots</summary>
<br/>

<p align="center"><img src="assets/demo/agents.webp" alt="Agents: packages you can pull from Hub" width="90%"></p>
<p align="center">Agents: packages you can pull from Hub</p>

<p align="center"><img src="assets/demo/plugins-marketplace.webp" alt="Plugin marketplace: environment and agent runtime plugins" width="90%"></p>
<p align="center">Plugin marketplace: environment and agent runtime plugins</p>

<p align="center"><img src="assets/demo/leaderboard-pareto.webp" alt="Pareto: pass rate vs cost" width="90%"></p>
<p align="center">Pareto: pass rate vs suite cost</p>

<p align="center"><img src="assets/demo/leaderboard-waffle.webp" alt="Waffle: per-task trial outcomes across models" width="90%"></p>
<p align="center">Waffle: per-task trial outcomes across models</p>

<p align="center"><img src="assets/demo/viewer-checks.webp" alt="Verifier: deterministic script checks" width="90%"></p>
<p align="center">Verifier: deterministic script checks</p>

</details>

## Documentation

Full documentation lives on the [ageval docs site](https://zju-real.github.io/ageval/en/docs/).

| Topic | Docs |
| --- | --- |
| Install & first run | [Install](https://zju-real.github.io/ageval/en/docs/getting-started/install/) · [First run](https://zju-real.github.io/ageval/en/docs/getting-started/first-run/) |
| Author a dataset | [Tutorial](https://zju-real.github.io/ageval/en/docs/author/tutorial/) · [Package layout](https://zju-real.github.io/ageval/en/docs/author/package-layout/) · [Write `run.py`](https://zju-real.github.io/ageval/en/docs/author/write-run/) · [Write an evaluator](https://zju-real.github.io/ageval/en/docs/author/write-evaluator/) |
| Plugins, agents & environments | [Switch agent & model](https://zju-real.github.io/ageval/en/docs/run/switch-agent/) · [Plugins](https://zju-real.github.io/ageval/en/docs/run/plugins/) · [ACP profiles](https://zju-real.github.io/ageval/en/docs/agents/acp-profiles/) · [Environments](https://zju-real.github.io/ageval/en/docs/agents/environments/) |
| Durable runs & reference | [Single task](https://zju-real.github.io/ageval/en/docs/run/single-task/) · [Suite](https://zju-real.github.io/ageval/en/docs/run/suite/) · [CLI reference](https://zju-real.github.io/ageval/en/docs/reference/cli/) · [Config fields](https://zju-real.github.io/ageval/en/docs/reference/config-fields/) · [Results & PASS](https://zju-real.github.io/ageval/en/docs/reference/results-and-pass/) |
| Viewer, Hub & hosted runs | [Local viewer](https://zju-real.github.io/ageval/en/docs/run/local-viewer/) · [Hub](https://zju-real.github.io/ageval/en/docs/share/hub/) · [Hosted jobs](https://zju-real.github.io/ageval/en/docs/share/hosted/) · [Registry](https://zju-real.github.io/ageval/en/docs/share/registry/) |
| Codebase & contributing | [Contributing & codebase map](https://zju-real.github.io/ageval/en/docs/contribute/contributing/) · [`examples/README.md`](examples/README.md) · [`ARCHITECTURE.md`](ARCHITECTURE.md) · [`AGENTS.md`](AGENTS.md) |

## Citation

If you use ageval in your research, please cite our [preprint](https://arxiv.org/abs/2612.28044).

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
