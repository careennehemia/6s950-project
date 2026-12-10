"""Concept memory: a DKVMN whose slots are named course concepts.

Slot i has a fixed key k_i, the frozen sentence embedding of concept i's name (the ATC standards that LLMKT's
annotation tags MathDial turns with), and a value v_t(i). At turn t, with q_t the embedding of the turn's concepts:
    w_t(i) = softmax_i(q_t . k_i / tau)                        (Eq. 1; tau is the one learned parameter here)
    p_t    = sigmoid(g[sum_i w_t(i) v_{t-1}(i); h_t])           (Eq. 2; h_t encodes the dialogue before the response)
    v_t(i) = v_{t-1}(i) * (1 - w_t(i) eps_t) + w_t(i) a_t       (Eq. 3; eps_t, a_t from the evidence e_t)
so a response never informs its own prediction.

Data, split and scored turns follow dialogue-kt (Scarlatos et al., 2025; MIT license, data/llmkt/) so AUCs are
comparable with the DKVMN and LLMKT baselines: typical dialogues (cutoff 1), train shuffled with seed 221 and split
80/20 into train/validation, dialogues with at least two labeled turns, every labeled turn but the first scored.

  python concept_memory.py train             # fits on MathDial, keeps the best-validation-loss epoch, reports test AUC
  python concept_memory.py sweep             # picks a configuration on validation AUC; test AUC over three seeds
  python concept_memory.py plain             # check: as plain DKVMN it should match dialogue-kt's DKVMN (0.605);
                                             # then concept memory vs plain DKVMN with paired CIs over test dialogues
  python concept_memory.py trace --run DIR   # concept estimates for simulated students, after `pilot.py memory`
Runs in its own process: pip's torch and anaconda's MKL numpy abort when loaded together (see conftest.py).
"""
import argparse
import itertools
import json
import math
import re
from ast import literal_eval
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

DATA = Path(__file__).parent.parent / "data" / "llmkt"
ENCODER = "all-mpnet-base-v2"  # the frozen encoder dialogue-kt's DKT-Sem uses
CHECKPOINT = DATA / "concept_memory.pt"


def apply_annotations(sample: dict) -> list[dict] | None:
    """dialogue-kt's apply_annotations for MathDial: a turn is labeled only if it has KCs, and the final turn's
    correctness comes from the dialogue's self-reported outcome. Adds the preceding student text as context."""
    anno = sample["annotation"]
    if "error" in anno:
        return None
    turns, prev_student = [], ""
    for t in sample["dialogue"]:
        a = anno.get(f"turn {t['turn']}", {"correct": None, "kcs": []})
        corr, kcs = a["correct"], a["kcs"]
        corr = None if not kcs else corr
        turns.append({"teacher": t["teacher"], "student": t["student"], "prev_student": prev_student,
                      "correct": corr, "kcs": kcs if corr is not None else []})
        prev_student = t["student"]
    last, outcome = turns[-1], sample["meta_data"].get("self_correctness")
    if last["kcs"] and last["correct"] is not None:
        last["correct"] = {"Yes": True, "No": False}.get(outcome)  # "Yes, but I had to reveal the answer" -> None
        if last["correct"] is None:
            last["kcs"] = []
    return turns


def load_split() -> dict[str, list[list[dict]]]:
    conv = {c: literal_eval for c in ["dialogue", "meta_data", "annotation"]}
    typical = lambda r: (r["meta_data"]["self_typical_confusion"] >= 1 and
                         r["meta_data"]["self_typical_interactions"] >= 1)
    train = pd.read_csv(DATA / "mathdial_train_atc.csv", converters=conv).sample(frac=1, random_state=221)
    train = train[train.apply(typical, axis=1)]
    test = pd.read_csv(DATA / "mathdial_test_atc.csv", converters=conv)
    test = test[test.apply(typical, axis=1)]
    cut = int(0.8 * len(train))

    def dialogues(df):
        out = []
        for _, row in df.iterrows():
            turns = apply_annotations(row.to_dict())
            labeled = [t for t in turns or [] if t["correct"] is not None]
            if len(labeled) > 1:  # nothing to predict otherwise
                out.append(labeled)
        return out
    return {"train": dialogues(train[:cut]), "val": dialogues(train[cut:]), "test": dialogues(test)}


def concept_names() -> list[str]:
    kc = json.loads((DATA / "kc_dict_mathdial_atc.json").read_text(encoding="utf-8"))
    return sorted(kc, key=kc.get)


_encoder = None


def embed(texts: list[str], cache_path: Path = DATA / "embeddings.pt") -> dict[str, torch.Tensor]:
    """Unit-norm sentence embeddings, cached on disk; the empty string maps to zeros."""
    global _encoder
    cache = torch.load(cache_path) if cache_path.exists() else {}
    todo = sorted({t for t in texts if t and t not in cache})
    if todo:
        if _encoder is None:
            from sentence_transformers import SentenceTransformer
            _encoder = SentenceTransformer(ENCODER, device="cpu")
        vecs = _encoder.encode(todo, batch_size=64, convert_to_tensor=True, normalize_embeddings=True,
                               show_progress_bar=len(todo) > 1000)
        cache.update(zip(todo, vecs.cpu()))
        tmp = cache_path.with_suffix(".tmp")
        torch.save(cache, tmp)
        tmp.replace(cache_path)  # atomic: another process may be reading the cache
    dim = next(iter(cache.values())).shape[0]
    return {t: cache[t] if t else torch.zeros(dim) for t in texts}


class ConceptMemory(nn.Module):
    def __init__(self, keys: torch.Tensor, d: int = 64, dropout: float = 0.0):
        super().__init__()
        n, d_text = keys.shape
        self.register_buffer("keys", keys)  # frozen: never updated
        self.log_tau = nn.Parameter(torch.tensor(math.log(0.05)))
        self.M0 = nn.Parameter(0.1 * torch.randn(n, d))
        self.h = nn.Sequential(nn.Linear(2 * d_text, d), nn.Tanh())  # [teacher turn; previous student turn]
        self.drop = nn.Dropout(dropout)
        self.g = nn.Sequential(nn.Linear(2 * d, d), nn.Tanh(), nn.Linear(d, 1))
        self.x = nn.Linear(2 * d_text, d)  # evidence e_t: concepts and the student's response...
        self.corr = nn.Embedding(2, d)  # ...and whether it is correct
        self.erase, self.add = nn.Linear(d, d), nn.Linear(d, d)

    def attention(self, q: torch.Tensor) -> torch.Tensor:  # Eq. 1
        return torch.softmax(q @ self.keys.T / self.log_tau.exp(), dim=-1)

    def predict(self, M: torch.Tensor, w: torch.Tensor, ctx: torch.Tensor) -> torch.Tensor:  # Eq. 2
        read = (w.unsqueeze(-1) * M).sum(1)
        return torch.sigmoid(self.g(self.drop(torch.cat([read, self.h(ctx)], -1)))).squeeze(-1)

    def write(self, M, w, q, student, r) -> torch.Tensor:  # Eq. 3
        x = torch.tanh(self.x(torch.cat([q, student], -1)) + self.corr(r))
        eps, a = torch.sigmoid(self.erase(x)), torch.tanh(self.add(x))
        w = w.unsqueeze(-1)
        return M * (1 - w * eps.unsqueeze(1)) + w * a.unsqueeze(1)

    def forward(self, q, ctx, student, r, mask) -> torch.Tensor:
        """Inputs are B x L (x dim); returns B x L predictions, step t made before r_t is written."""
        M = self.M0.expand(q.shape[0], -1, -1)
        preds = []
        for t in range(q.shape[1]):
            w = self.attention(q[:, t])
            preds.append(self.predict(M, w, ctx[:, t]))
            M2 = self.write(M, w, q[:, t], student[:, t], r[:, t].clamp(min=0))
            M = torch.where(mask[:, t, None, None], M2, M)
        return torch.stack(preds, 1)


class PlainDKVMN(ConceptMemory):
    """The original DKVMN (Zhang et al., 2017) built from the same code, to check it against dialogue-kt's DKVMN
    baseline (pyKT's model: 50 learned slots, dropout 0.2). Not named: the slots' keys are learned, and the turn's
    concept ids (q, a multi-hot vector) go through a learned embedding k. No temperature, no response text, and no
    dialogue context: g reads [memory; k], and erase/add come from k and correctness."""

    def __init__(self, n_concepts: int, d: int = 128, dropout: float = 0.2, slots: int = 50):
        super().__init__(torch.zeros(slots, d), d=d, dropout=dropout)
        del self.keys
        self.keys = nn.Parameter(torch.randn(slots, d) / math.sqrt(d))
        self.log_tau = nn.Parameter(torch.zeros(()), requires_grad=False)
        self.concept = nn.Linear(n_concepts, d, bias=False)

    def forward(self, q, ctx, student, r, mask) -> torch.Tensor:
        k = self.concept(q)
        return super().forward(k, torch.cat([k, torch.zeros_like(k)], -1), torch.zeros_like(k), r, mask)


def scored(mask: torch.Tensor) -> torch.Tensor:
    """Every labeled step but the first, as dialogue-kt scores the baselines."""
    out = mask.clone()
    out[:, 0] = False
    return out


def tensorize(dialogues: list[list[dict]], emb: dict, names: list[str], name_emb: torch.Tensor) -> dict:
    """name_emb: one vector per concept for q (the name embeddings; the identity matrix for PlainDKVMN)."""
    index = {n: i for i, n in enumerate(names)}
    B, L, D, E = len(dialogues), max(map(len, dialogues)), name_emb.shape[1], next(iter(emb.values())).shape[0]
    out = {"q": torch.zeros(B, L, D), "ctx": torch.zeros(B, L, 2 * E), "student": torch.zeros(B, L, E),
           "r": torch.full((B, L), -1, dtype=torch.long), "mask": torch.zeros(B, L, dtype=torch.bool)}
    for b, turns in enumerate(dialogues):
        for t, turn in enumerate(turns):
            q = name_emb[[index[k] for k in turn["kcs"]]].mean(0)
            out["q"][b, t] = q / q.norm()
            out["ctx"][b, t] = torch.cat([emb[turn["teacher"]], emb[turn["prev_student"]]])
            out["student"][b, t] = emb[turn["student"]]
            out["r"][b, t] = int(turn["correct"])
            out["mask"][b, t] = True
    return out


def loss_and_preds(model, data: dict, idx=None):
    d = {k: v[idx] for k, v in data.items()} if idx is not None else data
    p = model(**d)
    m = d["mask"]
    loss = nn.functional.binary_cross_entropy(p[m], d["r"][m].float())
    return loss, p, d


def metrics(p: torch.Tensor, d: dict) -> dict:
    from sklearn.metrics import accuracy_score, f1_score, roc_auc_score
    s = scored(d["mask"])
    y, pr = d["r"][s].numpy(), p[s].detach().numpy()
    return {"n": int(s.sum()), "auc": roc_auc_score(y, pr), "acc": accuracy_score(y, pr >= 0.5),
            "f1": f1_score(y, pr >= 0.5)}


def prepare(plain: bool = False) -> tuple[list[str], torch.Tensor, dict]:
    """plain: q is the turn's concept ids as a multi-hot vector, for PlainDKVMN."""
    split = load_split()
    names = concept_names()
    texts = names + [t[k] for ds in split.values() for d in ds for t in d for k in ("teacher", "student", "prev_student")]
    emb = embed(texts)
    name_emb = torch.stack([emb[n] for n in names])
    data = {k: tensorize(v, emb, names, torch.eye(len(names)) if plain else name_emb) for k, v in split.items()}
    for k, v in split.items():
        print(f"{k}: {len(v)} dialogues, {int(data[k]['mask'].sum())} labeled turns, "
              f"{int(scored(data[k]['mask']).sum())} scored")
    return names, name_emb, data


def fit(data: dict, name_emb: torch.Tensor, dim: int, lr: float, dropout: float, seed: int, args,
        plain: bool = False) -> dict:
    """Trains on 'train'; keeps the epoch with the lowest validation loss. Never looks at 'test'."""
    torch.manual_seed(seed)
    model = PlainDKVMN(len(name_emb), d=dim, dropout=dropout) if plain else ConceptMemory(name_emb, d=dim, dropout=dropout)
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-2)
    n, best, wait = data["train"]["mask"].shape[0], None, 0
    for epoch in range(1, args.epochs + 1):
        model.train()
        for idx in torch.randperm(n).split(args.batch_size):
            loss, _, _ = loss_and_preds(model, data["train"], idx)
            opt.zero_grad()
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            val_loss, p, d = loss_and_preds(model, data["val"])
        val = metrics(p, d)
        print(f"  epoch {epoch}: val loss {val_loss:.4f}, val AUC {val['auc']:.3f}", flush=True)
        if best is None or val_loss < best["val_loss"]:
            best = {"val_loss": val_loss.item(), "val_auc": val["auc"], "epoch": epoch,
                    "state": {k: v.clone() for k, v in model.state_dict().items()}}
            wait = 0
        elif (wait := wait + 1) >= args.patience:
            break
    model.load_state_dict(best["state"])
    return {**best, "model": model.eval()}


def test_metrics(model: ConceptMemory, data: dict) -> dict:
    with torch.no_grad():
        _, p, d = loss_and_preds(model, data["test"])
    return metrics(p, d)


def save(fitted: dict, names: list[str], cfg: dict) -> None:
    torch.save({"state": fitted["state"], "names": names, **cfg, "epoch": fitted["epoch"]}, CHECKPOINT)


def train(args) -> dict:
    names, name_emb, data = prepare()
    cfg = {"dim": args.dim, "lr": args.lr, "dropout": args.dropout}
    fitted = fit(data, name_emb, seed=args.seed, args=args, **cfg)
    save(fitted, names, cfg)
    result = {**cfg, "best_epoch": fitted["epoch"], **test_metrics(fitted["model"], data)}
    print("test:", json.dumps({k: round(v, 4) if isinstance(v, float) else v for k, v in result.items()}))
    (DATA / "concept_memory_test.json").write_text(json.dumps(result, indent=1))
    return result


SWEEP = {"dim": (16, 32, 64), "lr": (3e-4, 1e-3), "dropout": (0.0, 0.3)}


def sweep(args) -> dict:
    """Picks the configuration with the best validation AUC, then reports test metrics for it over three seeds.
    Test data is used only for that final configuration."""
    names, name_emb, data = prepare()
    grid = [dict(zip(SWEEP, v)) for v in itertools.product(*SWEEP.values())]
    tried = []
    for cfg in grid:
        print(f"config {cfg}", flush=True)
        f = fit(data, name_emb, seed=args.seed, args=args, **cfg)
        tried.append({**cfg, "val_auc": f["val_auc"], "val_loss": f["val_loss"], "epoch": f["epoch"]})
    best = max(tried, key=lambda t: t["val_auc"])
    cfg = {k: best[k] for k in SWEEP}
    print(f"selected on validation AUC: {cfg}", flush=True)
    runs = []
    for seed in (args.seed, args.seed + 1, args.seed + 2):
        f = fit(data, name_emb, seed=seed, args=args, **cfg)
        runs.append({"seed": seed, "epoch": f["epoch"], "val_auc": f["val_auc"], **test_metrics(f["model"], data)})
        if seed == args.seed:
            save(f, names, cfg)
    aucs = np.array([r["auc"] for r in runs])
    result = {"selected": cfg, "test_auc_mean": float(aucs.mean()), "test_auc_sd": float(aucs.std(ddof=1)),
              "seeds": runs, "grid": tried}
    print(f"test AUC over 3 seeds: {aucs.mean():.3f} +/- {aucs.std(ddof=1):.3f}")
    (DATA / "concept_memory_sweep.json").write_text(json.dumps(result, indent=1))
    return result


PLAIN = {"dim": 128, "lr": 1e-3, "dropout": 0.2}  # dialogue-kt's DKVMN run (emb_size 128, lr 1e-3; pyKT dropout)
DKVMN_BASELINE_AUC = 0.605  # dialogue-kt's DKVMN on the same split and scored turns (our reproduction)


def plain_check(args) -> dict:
    """Checks this implementation: as plain DKVMN it should land near dialogue-kt's DKVMN baseline. Then the tuned
    concept memory against plain DKVMN on the same test turns, with 95% CIs over test dialogues (paired)."""
    from metrics import auc_bootstrap
    names, _, data = prepare(plain=True)
    runs, first = [], None
    for seed in (args.seed, args.seed + 1, args.seed + 2):
        f = fit(data, torch.eye(len(names)), seed=seed, args=args, plain=True, **PLAIN)
        runs.append({"seed": seed, "epoch": f["epoch"], "val_auc": f["val_auc"], **test_metrics(f["model"], data)})
        if first is None:
            first = f["model"]
    model, _ = load_model()
    _, _, named = prepare()
    rows = []
    for name, m, d in (("concept memory", model, named["test"]), ("plain DKVMN", first, data["test"])):
        with torch.no_grad():
            p = m(**d)
        s = scored(d["mask"])
        rows.append(pd.DataFrame({"condition": name, "dialogue": s.nonzero()[:, 0].numpy(),
                                  "y": d["r"][s].numpy(), "p": p[s].numpy()}))
    ci = auc_bootstrap(pd.concat(rows), reference="plain DKVMN", unit="dialogue")
    aucs = np.array([r["auc"] for r in runs])
    result = {"plain_settings": PLAIN, "plain_test_auc_mean": float(aucs.mean()), "plain_test_auc_sd": float(aucs.std(ddof=1)),
              "dialogue_kt_dkvmn_auc": DKVMN_BASELINE_AUC, "seeds": runs,
              "paired_ci_over_test_dialogues": ci.to_dict(orient="records")}
    print(f"plain DKVMN test AUC over 3 seeds: {aucs.mean():.3f} +/- {aucs.std(ddof=1):.3f} "
          f"(dialogue-kt DKVMN: {DKVMN_BASELINE_AUC})")
    print(ci.to_string(index=False))
    (DATA / "plain_dkvmn_check.json").write_text(json.dumps(result, indent=1, default=float))
    return result


# ------------------------------------------------------------------ simulated students (dkvmn / combined conditions)

def short_name(concept: str, limit: int = 90) -> str:
    """First clause of an ATC standard, e.g. 'Use multiplication and division within 100 to solve word problems'."""
    s = re.split(r"(?<=[a-z0-9)])\.\s|, e\.g\.|;| \(", concept)[0].strip().rstrip(".")
    return s if len(s) <= limit else s[:limit].rsplit(" ", 1)[0] + "..."


def session_steps(turns: list[dict], evidence: list[dict]) -> list[dict]:
    """Memory updates from one session: student turns the extractor labeled correct or incorrect, with concepts."""
    students = [t["text"] for t in turns if t["role"] == "student"]
    steps = []
    for e in evidence:
        j = int(e["turn"].lstrip("S")) - 1
        if e["correctness"] in ("correct", "incorrect") and e["concepts"] and j < len(students):
            steps.append({"concepts": e["concepts"], "student": students[j], "correct": e["correctness"] == "correct"})
    return steps


@torch.no_grad()
def trace(model: ConceptMemory, names: list[str], sessions: list[list[dict]], top: int = 8) -> list[list[dict]]:
    """Run the memory through a student's sessions in order. After each session: the most practiced concepts
    (cumulative attention, at least half a turn), with mastery read from the slot alone (empty dialogue context)."""
    emb = embed([c for steps in sessions for s in steps for c in s["concepts"]] +
                [s["student"] for steps in sessions for s in steps])
    n = len(names)
    M, practiced, snapshots = model.M0.unsqueeze(0), torch.zeros(n), []
    for steps in sessions:
        for s in steps:
            q = torch.stack([emb[c] for c in s["concepts"]]).mean(0)
            q = (q / q.norm()).unsqueeze(0)
            w = model.attention(q)
            M = model.write(M, w, q, emb[s["student"]].unsqueeze(0), torch.tensor([int(s["correct"])]))
            practiced += w[0]
        mastery = model.predict(M.expand(n, -1, -1), torch.eye(n), torch.zeros(n, 2 * model.keys.shape[1]))
        snapshots.append([{"concept": short_name(names[i]), "mastery": round(float(mastery[i]), 3),
                           "turns": round(float(practiced[i]), 2)}
                          for i in practiced.argsort(descending=True)[:top].tolist() if practiced[i] >= 0.5])
    return snapshots


def load_model(path: Path = CHECKPOINT) -> tuple[ConceptMemory, list[str]]:
    ckpt = torch.load(path)
    names = ckpt["names"]
    emb = embed(names)
    model = ConceptMemory(torch.stack([emb[n] for n in names]), d=ckpt["dim"], dropout=ckpt.get("dropout", 0.0))
    model.load_state_dict(ckpt["state"])
    return model.eval(), names


def trace_run(run: Path) -> None:
    """Adds per-session concept estimates to RUN/memory.json (memory.render's dkvmn and combined conditions)."""
    model, names = load_model()
    mem = json.loads((run / "memory.json").read_text(encoding="utf-8"))
    by_student = {}
    for line in (run / "sessions.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        by_student.setdefault(r["student"], []).append(r)
    for sid, m in mem.items():
        recs = sorted(by_student[sid], key=lambda r: r["session"])
        m["concepts"] = trace(model, names, [session_steps(r["turns"], ev) for r, ev in zip(recs, m["evidence"])])
    (run / "memory.json").write_text(json.dumps(mem, indent=2), encoding="utf-8")
    print(f"Added concept estimates for {len(mem)} students to {run / 'memory.json'}")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["train", "sweep", "plain", "trace"])
    ap.add_argument("--run", type=Path, help="trace: run directory with sessions.jsonl and memory.json")
    ap.add_argument("--dim", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--dropout", type=float, default=0.0)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--patience", type=int, default=10)
    ap.add_argument("--seed", type=int, default=221)
    args = ap.parse_args(argv)
    if args.cmd == "train":
        train(args)
    elif args.cmd == "sweep":
        sweep(args)
    elif args.cmd == "plain":
        plain_check(args)
    else:
        trace_run(args.run)


if __name__ == "__main__":
    main()
