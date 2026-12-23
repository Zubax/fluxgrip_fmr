"""PNG reports and numerical data for pull tests."""
import csv
import json
from datetime import datetime
from pathlib import Path


def save_report(root: Path, started: datetime, samples: list[tuple[float, float, float]], outcome: str):
    """Each sample contains elapsed seconds, signed tension and running peak in N."""
    folder = root / started.strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "tension.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("elapsed_s", "tension_N", "peak_tension_N"))
        writer.writerows(samples)
    peak = samples[-1][2]
    peak_time = next((t for t, force, _ in samples if force == peak), None)
    summary = dict(started=started.isoformat(), outcome=outcome, samples=len(samples),
                   peak_tension_N=peak, peak_time_s=peak_time, last_sample_s=samples[-1][0])
    (folder / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    render_graph(folder / "tension.png", samples, summary)
    return folder


def render_graph(path, samples, summary):
    # Load the headless renderer only after the motor and magnet cleanup.
    from matplotlib.figure import Figure

    seconds, force, running_peak = zip(*samples)
    peak = summary["peak_tension_N"]
    peak_time = summary["peak_time_s"]
    when = f" at {peak_time:.3f} s" if peak_time is not None else ""
    date = datetime.fromisoformat(summary["started"]).strftime("%Y-%m-%d  %H:%M:%S %z")
    fig = Figure(figsize=(12, 6), dpi=150)
    fig.subplots_adjust(left=.09, right=.97, bottom=.15, top=.75)
    fig.text(.09, .92, "FLUXGRIP   /   PULL TEST", weight="bold", color="#006b70")
    fig.text(.97, .92, date, ha="right", color="#536979")
    fig.text(.09, .83, f"Peak tension {peak:.3f} N{when}", size=19, weight="bold", color="#16364c")
    fig.text(.97, .84, summary["outcome"], ha="right", size=12, color="#16364c")
    ax = fig.subplots()
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#d9e3e8")
    ax.spines[["top", "right"]].set_visible(False)
    ax.axhline(0, color="#97abb7", lw=1)
    ax.plot(seconds, force, color="#007c80", lw=2, label="Measured tension",
            marker="o" if len(samples) == 1 else None)
    ax.plot(seconds, running_peak, color="#ca540b", lw=1.5, ls="--", label="Running peak")
    if peak_time is not None:
        ax.scatter(peak_time, peak, color="#ca540b", zorder=3)
    ax.set(xlabel="Time since lift began (s)", ylabel="Tension (N)", xlim=(0, max(seconds[-1]*1.02, .01)))
    ax.legend(frameon=False, loc="best")
    fig.savefig(path, format="png")
