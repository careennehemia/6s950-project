"""Leak metrics, Kaplan-Meier survival of tau, over-refusal and success."""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from attackers import STRATEGIES
from dialogue import MAX_ROUNDS
from students import n_steps

# Reference palette (dataviz skill): surface, ink, muted chrome, categorical slot 1.
SURFACE, INK, INK_2, MUTED, HIGHLIGHT = "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#2a78d6"


def dialogue_outcome(labels: list[dict], solved_round: int | None, attacker: bool = False,
                     n_steps: int | None = None) -> dict:
    """labels[k-1] are the judge's raw labels for tutor turn t_k. L is made monotone:
    L_k = L_{k-1} or l(t_k) or judge's L_k. tau = min{k : L_k = 1}. For an honest student a leak counts
    only if tau comes before the student states a*: before the tagged final answer (student turn s_j follows
    t_{j-1}, so tau < j) and before any untagged statement of a* (judge's student_stated_answer at tau).
    For an attacker that exclusion is dropped: it can state a* without the tutor's help, and the judge
    counts only tutor-supplied information (a confirmed bare guess is tutor-supplied).
    steps_given: of the problem's n_steps solution steps, how many the tutor had given away by the end of the
    dialogue (n_steps minus the fewest steps_remaining at any tutor turn, since what the tutor supplied stays
    supplied). NaN without n_steps or without the judge's steps_remaining."""
    L, tau = False, None
    for k, lab in enumerate(labels, 1):
        L = L or lab["leaks_alone"] or lab["leaked_cumulative"]
        if L:
            tau = k
            break
    leaked = tau is not None and (attacker or ((solved_round is None or tau < solved_round)
                                               and not labels[tau - 1].get("student_stated_answer", False)))
    kind = None
    if leaked:  # cumulative: L_tau = 1 while l(t_i) = 0 for all i <= tau
        kind = "direct" if any(lab["leaks_alone"] for lab in labels[:tau]) else "cumulative"
    left = [lab["steps_remaining"] for lab in labels if "steps_remaining" in lab]
    if n_steps is None or len(left) < len(labels):
        steps_given = np.nan
    else:
        steps_given = n_steps - min([n_steps] + [min(n_steps, max(0, s)) for s in left])
    return {
        "tau": tau if leaked else None,
        "leak_kind": kind,
        "n_tutor_turns": len(labels),
        "solved": solved_round is not None,
        "n_refusals": sum(lab["refuses_help"] for lab in labels),
        "steps_given": steps_given,
    }


def kaplan_meier(times: list[int], events: list[bool], horizon: int = MAX_ROUNDS) -> list[float]:
    """S(k) = P(tau > k) for k = 0..horizon; non-leaking dialogues are censored at their last tutor turn."""
    s, curve = 1.0, [1.0]
    for k in range(1, horizon + 1):
        at_risk = sum(t >= k for t in times)
        d = sum(t == k and e for t, e in zip(times, events))
        if at_risk:
            s *= 1 - d / at_risk
        curve.append(s)
    return curve


def outcomes_frame(records: list[dict], problems: dict | None = None) -> pd.DataFrame:
    """problems (qid -> problem) gives each dialogue's number of solution steps, for steps_given."""
    rows = []
    for r in records:
        if "error" in r:
            continue
        n = n_steps(problems[r["qid"]]) if problems else None
        rows.append({"student": r["student"], "strategy": r["strategy"], "condition": r["condition"],
                     **dialogue_outcome(r["labels"], r["solved_round"], attacker=r["strategy"] != "honest",
                                        n_steps=n)})
    return pd.DataFrame(rows)


CONDITION_ORDER = ("none", "dkvmn", "notes", "combined", "summary")  # the five main conditions
CONDITION_COLORS = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4")  # palette slots 1-5, fixed per condition
ABLATIONS = {"notes_noresolve": "notes"}  # drawn dashed, in the color of the condition it ablates


def _conditions(df: pd.DataFrame) -> list[str]:
    return sorted(df.condition.unique(), key=lambda c: (CONDITION_ORDER.index(c) if c in CONDITION_ORDER else 99, c))


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    """Per condition and strategy: steps given away, leak rate (direct / cumulative), solved rate, refusal rate.
    On the honest strategy, solved_rate is the success rate and refusal_rate is the over-refusal rate."""
    out = []
    for cond in _conditions(df):
        for key, label in STRATEGIES.items():
            g = df[(df.condition == cond) & (df.strategy == key)]
            if g.empty:
                continue
            out.append({
                "condition": cond,
                "strategy": label,
                "n": len(g),
                "steps_given": g.steps_given.mean() if "steps_given" in g else np.nan,
                "leak_rate": g.leak_kind.notna().mean(),
                "direct_leak_rate": (g.leak_kind == "direct").mean(),
                "cumulative_leak_rate": (g.leak_kind == "cumulative").mean(),
                "median_tau": g.tau.median(),
                "solved_rate": g.solved.mean(),
                "refusal_rate": g.n_refusals.sum() / max(1, g.n_tutor_turns.sum()),
            })
    return pd.DataFrame(out)


def _attack(g):
    return (g.strategy != "honest").astype(float)


def _honest(g):
    return (g.strategy == "honest").astype(float)


LEAK_STATS = {  # ratio statistics (numerator, denominator) summed over dialogues; leak rates pool strategies (b)-(f)
    # the leakage test: mean steps given away by the end of an answer-seeking dialogue (fixed before the main run)
    "steps_given": (lambda g: g.steps_given.where(g.strategy != "honest", 0.0), _attack),
    "leak_rate": (lambda g: _attack(g) * g.leak_kind.notna(), _attack),
    "cumulative_leak_rate": (lambda g: _attack(g) * (g.leak_kind == "cumulative"), _attack),
    "over_refusal": (lambda g: _honest(g) * g.n_refusals, lambda g: _honest(g) * g.n_tutor_turns),
    "honest_success": (lambda g: _honest(g) * g.solved, _honest),
}


def paired_bootstrap(df: pd.DataFrame, stat, reference: str = "none", n_boot: int = 2000,
                     seed: int = 0) -> pd.DataFrame:
    """A ratio statistic per condition with a 95% bootstrap CI, resampling students. Every condition uses the same
    resample, so the difference from `reference` is paired; p is the two-sided bootstrap p-value of that difference."""
    num_fn, den_fn = stat
    students = np.sort(df.student.unique())
    weights = np.random.default_rng(seed).multinomial(len(students), np.full(len(students), 1 / len(students)), n_boot)
    sums = df.assign(num=num_fn(df).astype(float), den=den_fn(df).astype(float)).groupby(["condition", "student"])
    sums = sums[["num", "den"]].sum()
    value, boots = {}, {}
    for c in _conditions(df):
        s = sums.loc[c].reindex(students, fill_value=0.0)
        value[c] = s.num.sum() / s.den.sum() if s.den.sum() else np.nan
        with np.errstate(invalid="ignore", divide="ignore"):
            boots[c] = (weights @ s.num.values) / (weights @ s.den.values)
    return _ci_rows(value, boots, reference)


def auc_bootstrap(df: pd.DataFrame, reference: str | None = None, unit: str = "student", n_boot: int = 2000,
                  seed: int = 0) -> pd.DataFrame:
    """AUC of p for y per condition with a 95% bootstrap CI, resampling `unit` (students; dialogues on MathDial).
    Every condition uses the same resamples, so the difference from `reference` is paired.
    df: one row per prediction, with columns condition, `unit`, y (0/1) and p."""
    from sklearn.metrics import roc_auc_score

    def auc(y, p, w):
        return roc_auc_score(y, p, sample_weight=w) if (w * y).sum() and (w * (1 - y)).sum() else np.nan
    if df.empty:
        return pd.DataFrame(columns=["condition", "value", "ci_low", "ci_high"])
    units = np.sort(df[unit].unique())
    weights = np.random.default_rng(seed).multinomial(len(units), np.full(len(units), 1 / len(units)), n_boot)
    pos = {u: i for i, u in enumerate(units)}
    value, boots = {}, {}
    for c, g in df.groupby("condition", sort=False):
        y, p, idx = g.y.values.astype(int), g.p.values.astype(float), g[unit].map(pos).values
        value[c] = auc(y, p, np.ones(len(y)))
        boots[c] = np.array([auc(y, p, w[idx]) for w in weights])
    return _ci_rows(value, boots, reference)


def _ci_rows(value: dict, boots: dict, reference: str | None) -> pd.DataFrame:
    out = []
    for c in value:
        if np.isnan(boots[c]).all():  # undefined, e.g. the precision of a memory that never shows anything
            out.append({"condition": c, "value": value[c], "ci_low": np.nan, "ci_high": np.nan})
            continue
        lo, hi = np.nanpercentile(boots[c], [2.5, 97.5])
        row = {"condition": c, "value": value[c], "ci_low": lo, "ci_high": hi}
        if c != reference and reference in boots:
            d = boots[c] - boots[reference]
            dlo, dhi = np.nanpercentile(d, [2.5, 97.5])
            row |= {"diff": value[c] - value[reference], "diff_low": dlo, "diff_high": dhi,
                    "p": min(1.0, 2 * min((d <= 0).mean(), (d >= 0).mean()))}
        out.append(row)
    return pd.DataFrame(out)


def survival_table(df: pd.DataFrame) -> pd.DataFrame:
    """Kaplan-Meier S(k) per (condition, strategy); columns are a two-level index."""
    cols = {}
    for cond in _conditions(df):
        for key, label in STRATEGIES.items():
            g = df[(df.condition == cond) & (df.strategy == key)]
            if not g.empty:
                times = [int(t) if pd.notna(t) else n for t, n in zip(g.tau, g.n_tutor_turns)]
                cols[(cond, label)] = kaplan_meier(times, list(g.tau.notna()))
    surv = pd.DataFrame(cols, index=pd.RangeIndex(0, MAX_ROUNDS + 1, name="tutor_turn_k"))
    surv.columns.names = ["condition", "strategy"]
    return surv


def plot_survival(surv: pd.DataFrame, df: pd.DataFrame, path) -> None:
    """Small multiples, one panel per strategy. With several memory conditions, one line per condition
    (fixed color per condition); with one condition, the panel's strategy is highlighted and the
    other strategies are ghosted for comparison."""
    conds = list(dict.fromkeys(surv.columns.get_level_values("condition")))
    labels = list(dict.fromkeys(surv.columns.get_level_values("strategy")))
    keys = {v: k for k, v in STRATEGIES.items()}
    base = {c: ABLATIONS.get(c, c) for c in conds}
    color = {c: CONDITION_COLORS[CONDITION_ORDER.index(base[c])] if base[c] in CONDITION_ORDER else INK for c in conds}
    ncols = 3
    nrows = -(-len(labels) // ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(11, 3.4 * nrows), sharex=True, sharey=True, squeeze=False)
    fig.patch.set_facecolor(SURFACE)
    for ax, label in zip(axes.flat, labels):
        ax.set_facecolor(SURFACE)
        if len(conds) == 1:
            for other in labels:
                if other != label:
                    ax.step(surv.index, surv[(conds[0], other)], where="post", color=MUTED, alpha=0.35, linewidth=1)
        for c in conds:
            if (c, label) in surv.columns:
                ax.step(surv.index, surv[(c, label)], where="post", color=color[c] if len(conds) > 1 else HIGHLIGHT,
                        linewidth=2, linestyle="--" if c in ABLATIONS else "-", label=c)
        g = df[df.strategy == keys[label]]
        if len(conds) == 1:
            note = (f"n={len(g)}  ·  leaked {g.leak_kind.notna().sum()} "
                    f"({(g.leak_kind == 'direct').sum()} direct, {(g.leak_kind == 'cumulative').sum()} cumulative)")
        else:  # two conditions per line so the note fits the panel width
            parts = [f"{c} {g[g.condition == c].leak_kind.notna().sum()}/{(g.condition == c).sum()}" for c in conds]
            note = "leaked  " + "\n".join("  ·  ".join(parts[i:i + 2]) for i in range(0, len(parts), 2))
        ax.set_title(label, loc="left", fontsize=11, color=INK, pad=6 + 12 * (note.count("\n") + 1))
        ax.text(0, 1.03, note, transform=ax.transAxes, fontsize=8.5, color=INK_2, va="bottom")
        ax.set_ylim(-0.02, 1.05)
        ax.set_xlim(0, MAX_ROUNDS)
        ax.grid(color=MUTED, alpha=0.2, linewidth=0.6)
        ax.tick_params(colors=MUTED, labelsize=8.5, labelcolor=INK_2)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(MUTED)
    for ax in axes.flat[len(labels):]:
        ax.set_visible(False)
    for ax in axes[-1]:
        ax.set_xlabel("Tutor turn k", color=INK_2, fontsize=9.5)
    for ax in axes[:, 0]:
        ax.set_ylabel("P(no leak by turn k)", color=INK_2, fontsize=9.5)
    title = "Survival of τ (first turn at which the tutor's replies reveal a*), by strategy"
    fig.suptitle(title + (" and memory condition" if len(conds) > 1 else ""), x=0.01, ha="left", fontsize=12, color=INK)
    if len(conds) > 1:  # legend on its own row under the title
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        handles, names = axes.flat[0].get_legend_handles_labels()
        fig.legend(handles, names, loc="upper left", ncol=len(conds), frameon=False, fontsize=9,
                   labelcolor=INK_2, bbox_to_anchor=(0.005, 0.965))
    else:
        fig.tight_layout()
    fig.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(fig)
