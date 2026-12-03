"""
GA 稳定性测试: 对 solve.py 的 audio / image 模式各连跑 N 次。

每次调用都是独立子进程 (干净基线: 新进程 + 新浏览器 + 新指纹), 逐行记录带时间戳的日志,
硬超时后杀整棵进程树, 每次的截图 / 音频归档到独立目录, 结果增量写入 results.jsonl,
结束时生成 summary.md。日志是唯一事实源, 可用 --reparse 从日志重建汇总。

    python stability_test.py                                   # audio×10 → image×10, 有头
    python stability_test.py --modes image --runs 5 --headless
    python stability_test.py --out stability/ga_1 --pause 10
    python stability_test.py --reparse stability/ga_1          # 只重建 results.jsonl / summary.md
"""

import os
import re
import sys
import json
import time
import shutil
import argparse
import statistics
import subprocess
import threading
from pathlib import Path
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
ARTIFACT_DIRS = {"screenshots": HERE / "debug_screenshots", "audio": HERE / "debug_audio"}
LOG_LINE_RE = re.compile(r"^\[\s*([\d.]+)s\] (.*)$")


def rel(p: Path) -> str:
    try:
        return str(p.resolve().relative_to(HERE))
    except ValueError:
        return str(p)


# ----------------------------------------------------------------------------
# 单次运行
# ----------------------------------------------------------------------------
def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    else:
        import signal
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            pass


def move_dir_contents(src: Path, dst: Path) -> int:
    """把 src 下所有文件移到 dst, 返回移动数量"""
    if not src.exists():
        return 0
    files = [p for p in src.iterdir() if p.is_file()]
    if files:
        dst.mkdir(parents=True, exist_ok=True)
        for p in files:
            shutil.move(str(p), str(dst / p.name))
    return len(files)


def run_once(mode: str, idx: int, run_dir: Path, args) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    # 清空产物目录 (首次调用时上一次 GA 的产物已被 main 归档到 _pre_existing)
    for d in ARTIFACT_DIRS.values():
        move_dir_contents(d, run_dir / "_stale")

    cmd = [sys.executable, str(HERE / "solve.py"), "--mode", mode, "--json",
           "--timeout", str(args.solve_timeout)]
    if args.headless:
        cmd.append("--headless")
    if args.proxy is not None:
        cmd += ["--proxy", args.proxy]

    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    popen_kw = {}
    if os.name == "nt":
        popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kw["start_new_session"] = True

    lines = []  # (秒, 文本)
    log_path = run_dir / "run.log"
    t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=str(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, **popen_kw)

    def reader():
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"# cmd: {' '.join(cmd)}\n# start: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            for raw in proc.stdout:
                ts = time.time() - t0
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                lines.append((ts, text))
                f.write(f"[{ts:7.1f}s] {text}\n")
                f.flush()

    th = threading.Thread(target=reader, daemon=True)
    th.start()

    timed_out = False
    try:
        proc.wait(timeout=args.hard_timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(proc.pid)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
    th.join(timeout=15)
    wall = time.time() - t0

    moved = {k: move_dir_contents(d, run_dir / k) for k, d in ARTIFACT_DIRS.items()}

    rec = parse_lines(lines, mode)
    rec.update(run=idx, mode=mode, wall=round(wall, 1), exit_code=proc.returncode,
               timed_out=timed_out, artifacts=moved, log=rel(log_path),
               started=time.strftime("%H:%M:%S", time.localtime(t0)))
    if timed_out and not rec.get("error"):
        rec["error"] = f"hard timeout {args.hard_timeout}s (killed)"
    return rec


# ----------------------------------------------------------------------------
# 日志解析
# ----------------------------------------------------------------------------
def first_ts(lines, *needles):
    for ts, text in lines:
        if all(n in text for n in needles):
            return round(ts, 1)
    return None


def count(lines, needle):
    return sum(1 for _, t in lines if needle in t)


def parse_lines(lines, mode: str) -> dict:
    rec = {"success": False, "elapsed": None, "token_len": None, "error": None}

    # 最终 JSON 行 (solve.py --json)
    for _, text in reversed(lines):
        s = text.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                j = json.loads(s)
            except json.JSONDecodeError:
                continue
            rec["success"] = bool(j.get("success"))
            rec["elapsed"] = j.get("elapsed")
            rec["error"] = j.get("error")
            rec["token_len"] = len(j["token"]) if j.get("token") else None
            break
    else:
        # 没有 JSON: 进程被杀或崩溃, 取最后一行非空文本作为线索
        tail = [t for _, t in lines if t.strip()][-3:]
        if tail:
            rec["error"] = "no result json; tail: " + " | ".join(tail)[:300]

    # 阶段时间点 (由本脚本读取子进程输出时打的时间戳)
    rec["t_models"] = first_ts(lines, "加载完成") if mode == "audio" else first_ts(lines, "GroundingDINO 加载完成")
    rec["t_page"] = first_ts(lines, "正在打开页面")
    rec["t_click"] = first_ts(lines, "点击验证框")
    rec["t_ok"] = first_ts(lines, "验证成功")
    rec["challenge"] = round(rec["t_ok"] - rec["t_click"], 1) if rec["t_ok"] and rec["t_click"] else None
    rec["google_errors"] = [t.split("Google 提示", 1)[1].strip(":： ") for _, t in lines if "❌ Google 提示" in t]
    rec["warnings"] = [t.strip() for _, t in lines if "⚠️" in t][:8]

    if mode == "audio":
        rounds = [int(m.group(1)) for _, t in lines for m in [re.search(r"音频第 (\d+) 轮", t)] if m]
        rec["rounds"] = max(rounds) if rounds else 0
        rec["transcripts"] = [
            {"sec": float(m.group(1)), "raw": m.group(2), "text": m.group(3)}
            for _, t in lines for m in [re.search(r"转写 \(([\d.]+)s\): raw='(.*?)' -> '(.*?)'$", t)] if m
        ]
        rec["audio_secs"] = [float(m.group(1)) for _, t in lines
                             for m in [re.search(r"音频 ([\d.]+)s 播放完毕", t)] if m]
        rec["rate_limited"] = count(lines, "🚫") > 0 or bool(rec["error"] and "rate limited" in rec["error"])
        rec["reloads"] = count(lines, "音频未更新") + count(lines, "转写为空")
        rec["no_challenge"] = count(lines, "无挑战直接通过") > 0
    else:
        rounds = [int(m.group(1)) for _, t in lines for m in [re.search(r"第 (\d+) 次循环检测", t)] if m]
        rec["rounds"] = max(rounds) if rounds else 0
        # 题目序列: "📝 题目要求:" 的下一行是类别文本; 引擎来自 "将使用 X 检测"
        prompts = []
        for i, (_, t) in enumerate(lines):
            if "📝 题目要求" in t:
                cat = lines[i + 1][1].strip() if i + 1 < len(lines) else "?"
                engine = ""
                grid = ""
                for _, t2 in lines[i + 1:i + 12]:
                    m = re.search(r"将使用 (YOLO|GroundingDINO) 检测", t2)
                    if m and not engine:
                        engine = "Y" if m.group(1) == "YOLO" else "D"
                    if "不支持的类别" in t2:
                        engine = "X"
                    g = re.search(r"静态验证模式 \((\dx\d)\)", t2)
                    if g:
                        grid = g.group(1)
                    elif "动态验证模式" in t2:
                        grid = "dyn"
                    if "📝 题目要求" in t2:
                        break
                prompts.append(f"{cat}[{engine}{',' + grid if grid else ''}]")
        rec["prompts"] = prompts
        rec["unsupported"] = count(lines, "不支持的类别")
        rec["deadlocks"] = count(lines, "陷入死局")
        rec["select_more"] = len(rec["google_errors"])
        rec["relaxed"] = count(lines, "降阈值重检")
        rec["none_found"] = count(lines, "本轮未发现目标")
        rec["dynamic"] = count(lines, "检测到动态验证模式")
    return rec


def parse_log_file(path: Path, mode: str) -> dict:
    lines = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = LOG_LINE_RE.match(raw)
        if m:
            lines.append((float(m.group(1)), m.group(2)))
    rec = parse_lines(lines, mode)
    rec["wall"] = round(lines[-1][0], 1) if lines else None
    return rec


# ----------------------------------------------------------------------------
# 汇总
# ----------------------------------------------------------------------------
def stats(values):
    v = [x for x in values if isinstance(x, (int, float))]
    if not v:
        return "-"
    s = f"mean {statistics.mean(v):.1f} / median {statistics.median(v):.1f} / min {min(v):.1f} / max {max(v):.1f}"
    if len(v) > 1:
        s += f" / sd {statistics.stdev(v):.1f}"
    return s


def one_line(rec: dict) -> str:
    ok = "✅" if rec["success"] else ("⏰" if rec.get("timed_out") else "❌")
    el = f"{rec['elapsed']:.1f}s" if rec.get("elapsed") else f"wall {rec.get('wall')}s"
    ch = f" ch={rec['challenge']}s" if rec.get("challenge") else ""
    if rec["mode"] == "audio":
        detail = " ; ".join(t["text"] for t in rec.get("transcripts", [])) or ("无挑战" if rec.get("no_challenge") else "")
        if rec.get("rate_limited"):
            detail = "🚫 rate limited " + detail
    else:
        detail = " → ".join(rec.get("prompts", []))
    err = f" | {rec['error'][:100]}" if rec.get("error") else ""
    return f"[{rec['mode']} {rec['run']:>2}] {ok} {el}{ch} rounds={rec.get('rounds', 0)} {detail}{err}"


def summarize(results: list, out_dir: Path, args_desc: str) -> str:
    md = [f"# GA 稳定性测试汇总", "", f"- 目录: `{out_dir}`", f"- 参数: {args_desc}",
          f"- 生成: {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    for mode in ("audio", "image"):
        rs = [r for r in results if r["mode"] == mode]
        if not rs:
            continue
        ok = [r for r in rs if r["success"]]
        md += [f"## {mode}: {len(ok)}/{len(rs)} 成功 ({100 * len(ok) / len(rs):.0f}%)", ""]
        md += [f"- 总耗时 elapsed (成功): {stats([r['elapsed'] for r in ok])}",
               f"- 挑战耗时 (点复选框→打钩, 成功): {stats([r['challenge'] for r in ok])}",
               f"- 模型加载完成时刻: {stats([r['t_models'] for r in rs])}",
               f"- 轮次 (成功): {stats([r['rounds'] for r in ok])}"]
        if mode == "audio":
            rl = [r["run"] for r in rs if r.get("rate_limited")]
            md.append(f"- 音频被封禁/限流: {len(rl)} 次" + (f" (run {rl})" if rl else ""))
            multi = [r["run"] for r in ok if r["rounds"] > 1]
            md.append(f"- 需要 >1 轮才通过: {len(multi)} 次" + (f" (run {multi})" if multi else ""))
            tsec = [t["sec"] for r in rs for t in r.get("transcripts", [])]
            md.append(f"- whisper 转写耗时: {stats(tsec)}")
        else:
            md.append(f"- 换题统计: 不支持类别 {sum(r.get('unsupported', 0) for r in rs)} 次, "
                      f"死局强刷 {sum(r.get('deadlocks', 0) for r in rs)} 次, "
                      f"\"选更多\"提示 {sum(r.get('select_more', 0) for r in rs)} 次, "
                      f"降阈值重检 {sum(r.get('relaxed', 0) for r in rs)} 次, "
                      f"动态题 {sum(r.get('dynamic', 0) for r in rs)} 轮")
            cats = Counter(p.split("[")[0] for r in rs for p in r.get("prompts", []))
            md.append("- 类别出现次数: " + ", ".join(f"{c} {n}" for c, n in cats.most_common()))
        errs = Counter((r["error"] or "")[:60] for r in rs if not r["success"])
        if errs:
            md.append("- 失败原因: " + "; ".join(f"`{e}` ×{n}" for e, n in errs.most_common()))
        md += ["", "| run | 开始 | 结果 | elapsed | wall | 挑战 | 轮次 | 详情 | 错误 |", "|---|---|---|---|---|---|---|---|---|"]
        for r in rs:
            if mode == "audio":
                detail = " ; ".join(t["text"] for t in r.get("transcripts", []))
                if r.get("rate_limited"):
                    detail = "🚫 " + detail
            else:
                detail = " → ".join(r.get("prompts", []))
            md.append(f"| {r['run']} | {r.get('started', '')} | {'✅' if r['success'] else '❌'} | "
                      f"{r['elapsed'] if r['elapsed'] is not None else '-'} | {r.get('wall', '-')} | "
                      f"{r['challenge'] if r.get('challenge') else '-'} | {r.get('rounds', 0)} | "
                      f"{detail.replace('|', '/')} | {(r['error'] or '').replace('|', '/')[:80]} |")
        md.append("")
    return "\n".join(md)


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def reparse(out_dir: Path):
    results = []
    for mode_dir in sorted(out_dir.iterdir()):
        if not mode_dir.is_dir() or mode_dir.name not in ("audio", "image"):
            continue
        for run_dir in sorted(mode_dir.iterdir()):
            log = run_dir / "run.log"
            if not log.exists():
                continue
            rec = parse_log_file(log, mode_dir.name)
            rec.update(run=int(run_dir.name.split("_")[-1]), mode=mode_dir.name,
                       log=rel(log), started="")
            results.append(rec)
    return results


def write_results(results: list, path: Path) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="reCAPTCHA v2 solver GA stability test")
    ap.add_argument("--modes", default="audio,image", help="逗号分隔, 按顺序执行")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--proxy", default=None, help="透传给 solve.py; 默认不传 (用 solve.py 自己的默认值)")
    ap.add_argument("--solve-timeout", type=int, default=200, help="透传 solve.py --timeout")
    ap.add_argument("--hard-timeout", type=int, default=320, help="子进程硬超时 (秒), 超时杀进程树")
    ap.add_argument("--pause", type=float, default=5, help="两次之间的间隔秒数")
    ap.add_argument("--out", default=None, help="输出目录, 默认 stability/<时间戳>")
    ap.add_argument("--reparse", default=None, help="仅从该目录的日志重建 results/summary")
    args = ap.parse_args()

    if args.reparse:
        out_dir = Path(args.reparse).resolve()
        results = reparse(out_dir)
        write_results(results, out_dir / "results.jsonl")
        md = summarize(results, out_dir, "reparse")
        (out_dir / "summary.md").write_text(md, encoding="utf-8")
        print(md)
        return

    out_dir = (Path(args.out) if args.out else HERE / "stability" / time.strftime("%Y%m%d_%H%M%S")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    proxy_desc = "(default)" if args.proxy is None else (args.proxy or "(none)")
    args_desc = (f"modes={args.modes} runs={args.runs} headless={args.headless} proxy={proxy_desc} "
                 f"solve_timeout={args.solve_timeout}s hard_timeout={args.hard_timeout}s pause={args.pause}s")
    print(f"📂 输出: {out_dir}\n⚙️ {args_desc}")

    # 上一次 GA 留下的产物先归档, 不直接删
    for k, d in ARTIFACT_DIRS.items():
        n = move_dir_contents(d, out_dir / "_pre_existing" / k)
        if n:
            print(f"📦 归档运行前残留 {k}: {n} 个文件 → _pre_existing/{k}")

    results_path = out_dir / "results.jsonl"
    results = []
    crashes = 0  # 子进程没产出结果 JSON 且不是硬超时: 解释器/导入级崩溃, 属于环境问题而非求解失败
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    t_batch = time.time()
    try:
        for mode in modes:
            print(f"\n======== {mode} × {args.runs} ========")
            for i in range(1, args.runs + 1):
                run_dir = out_dir / mode / f"run_{i:02d}"
                existing = run_dir / "run.log"
                if existing.exists():
                    # 断点续跑: 上次批次已跑过的 run 直接从日志恢复, 不重跑不覆盖
                    rec = parse_log_file(existing, mode)
                    rec.update(run=i, mode=mode, log=rel(existing), started="(resumed)")
                    results.append(rec)
                    write_results(results, results_path)
                    print("↩️ " + one_line(rec), flush=True)
                    continue
                rec = run_once(mode, i, run_dir, args)
                results.append(rec)
                write_results(results, results_path)
                print(one_line(rec), flush=True)
                if (rec.get("error") or "").startswith("no result json") and not rec.get("timed_out"):
                    crashes += 1
                    if i == 1:
                        print(f"💥 {mode} 首次运行即崩溃 (无结果 JSON), 判定为环境问题, 跳过该模式剩余 {args.runs - 1} 次",
                              file=sys.stderr, flush=True)
                        break
                if i < args.runs or mode != modes[-1]:
                    time.sleep(args.pause)
    except KeyboardInterrupt:
        print("\n🛑 中断, 汇总已完成的部分")

    md = summarize(results, out_dir, args_desc + f" | 批次总耗时 {(time.time() - t_batch) / 60:.1f} min")
    (out_dir / "summary.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print(f"📝 summary: {out_dir / 'summary.md'}")
    if crashes:
        print(f"💥 {crashes} 次运行崩溃 (无结果 JSON), 以退出码 2 结束", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
