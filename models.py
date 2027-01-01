# ============================================================
#  models.py - the maths: football goals model, basketball
#  ratings, tennis Elo, name matching, odds helpers.
#  No network and no Telegram in this file (easy to test).
# ============================================================
import math
import re
import unicodedata
from difflib import SequenceMatcher

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.stats import nbinom, norm, poisson

from config import BOOK_MARGIN, FIRST_HALF_SHARE, DRAW_AT_MINUTES


# ══════════════════════════════════════════════════════════════
#  Small scipy-only regressions (replace scikit-learn so the bot
#  also runs on phones / Termux where sklearn cannot be installed).
#  Same objectives as sklearn's PoissonRegressor and Ridge:
#   Poisson: mean(sw * (exp(eta) - y*eta)) + alpha/2 * ||coef||^2, intercept unpenalized
#   Ridge:   sum(sw * (y - Xb - b0)^2) + alpha * ||b||^2, intercept unpenalized
# ══════════════════════════════════════════════════════════════
class _PoissonGLM:
    def __init__(self, alpha=1.0, max_iter=1000, tol=1e-6):
        self.alpha, self.max_iter, self.tol = alpha, max_iter, tol

    def fit(self, X, y, sample_weight=None):
        from scipy.optimize import minimize
        X = sp.csr_matrix(X)
        y = np.asarray(y, dtype=float)
        sw = np.ones(len(y)) if sample_weight is None else np.asarray(sample_weight, dtype=float)
        S = sw.sum()
        p = X.shape[1]

        def f(theta):
            b0, w = theta[0], theta[1:]
            eta = X @ w + b0
            mu = np.exp(np.clip(eta, -30, 30))
            loss = np.sum(sw * (mu - y * eta)) / S + 0.5 * self.alpha * np.dot(w, w)
            g_eta = sw * (mu - y) / S
            grad = np.empty(p + 1)
            grad[0] = g_eta.sum()
            grad[1:] = X.T @ g_eta + self.alpha * w
            return loss, grad

        theta0 = np.zeros(p + 1)
        theta0[0] = np.log(max(np.average(y, weights=sw), 1e-8))
        res = minimize(f, theta0, jac=True, method="L-BFGS-B",
                       options={"maxiter": self.max_iter, "gtol": min(self.tol, 1e-8)})
        self.intercept_ = float(res.x[0])
        self.coef_ = res.x[1:]
        return self


class _Ridge:
    def __init__(self, alpha=1.0):
        self.alpha = alpha

    def fit(self, X, y, sample_weight=None):
        X = sp.csr_matrix(X).toarray() if sp.issparse(X) else np.asarray(X, dtype=float)
        y = np.asarray(y, dtype=float)
        w = np.ones(len(y)) if sample_weight is None else np.asarray(sample_weight, dtype=float)
        S = w.sum()
        xbar = (w[:, None] * X).sum(axis=0) / S
        ybar = np.dot(w, y) / S
        Xc, yc = X - xbar, y - ybar
        A = Xc.T @ (Xc * w[:, None]) + self.alpha * np.eye(X.shape[1])
        b = np.linalg.solve(A, Xc.T @ (w * yc))
        self.coef_ = b
        self.intercept_ = float(ybar - xbar @ b)
        return self

    def predict(self, X):
        X = sp.csr_matrix(X) if sp.issparse(X) else np.asarray(X, dtype=float)
        return X @ self.coef_ + self.intercept_


# ══════════════════════════════════════════════════════════════
#  Names
# ══════════════════════════════════════════════════════════════
_STOP = {"fc", "afc", "cf", "sc", "ac", "as", "ssc", "fk", "sk", "club", "de", "the", "cd", "ud", "rc", "sv", "vfb", "vfl", "1", "fsv"}


def _strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm_text(s: str) -> str:
    s = _strip_accents(str(s)).lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_team(s: str) -> str:
    toks = [t for t in norm_text(s).split() if t not in _STOP]
    return " ".join(toks)


def same_team(a: str, b: str) -> bool:
    na, nb = norm_team(a), norm_team(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if (na in nb or nb in na) and min(len(na), len(nb)) >= 5:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= 0.84


def same_player(a: str, b: str) -> bool:
    ta, tb = norm_text(a).split(), norm_text(b).split()
    if not ta or not tb:
        return False
    if norm_text(a) == norm_text(b):
        return True
    return ta[-1] == tb[-1] and ta[0][0] == tb[0][0]


# ══════════════════════════════════════════════════════════════
#  Odds helpers
# ══════════════════════════════════════════════════════════════
def est_odds(p: float, margin: float = BOOK_MARGIN) -> float:
    """What a bookmaker would roughly offer for probability p (margin included)."""
    p = min(0.995, max(0.01, p))
    return max(1.01, round(1.0 / (p * (1.0 + margin)), 2))


def fair_odds(p: float) -> float:
    p = min(0.995, max(0.01, p))
    return round(1.0 / p, 2)


def devig(prices: list[float]) -> list[float]:
    """Remove the bookmaker margin (proportional method). prices are decimal odds."""
    inv = [1.0 / p for p in prices if p and p > 1.0]
    if len(inv) != len(prices) or not inv:
        return []
    s = sum(inv)
    return [x / s for x in inv]


# ══════════════════════════════════════════════════════════════
#  Football: Poisson goals model (attack / defence per team)
# ══════════════════════════════════════════════════════════════
def _to_date(series) -> pd.Series:
    return pd.to_datetime(series, utc=True, errors="coerce").dt.tz_localize(None)


class GoalModel:
    """log(lambda) = base + league + home_adv + attack[team] + defence[opponent]
    Fitted with a ridge-penalised Poisson regression; recent matches weigh more."""

    def __init__(self, half_life_days: float = 300.0, alpha: float = 0.005, value_col=("home_goals", "away_goals")):
        self.half_life = half_life_days
        self.alpha = alpha
        self.cols = value_col
        self.teams: dict[str, int] = {}
        self.leagues: dict[str, int] = {}
        self.fitted = False
        self.n_matches = 0
        self.dispersion = None  # used by corner subclass

    def _design(self, df: pd.DataFrame):
        n = len(self.teams)
        L = len(self.leagues)
        rows, cols, vals, y = [], [], [], []
        r = 0
        for h, a, lg, hg, ag in zip(df["home_team"], df["away_team"], df["league_key"], df[self.cols[0]], df[self.cols[1]]):
            li = self.leagues.get(lg)
            for att, dfn, is_home, goals in ((h, a, 1, hg), (a, h, 0, ag)):
                rows += [r, r]; cols += [self.teams[att], n + self.teams[dfn]]; vals += [1.0, 1.0]
                if is_home:
                    rows.append(r); cols.append(2 * n); vals.append(1.0)
                if li is not None:
                    rows.append(r); cols.append(2 * n + 1 + li); vals.append(1.0)
                y.append(goals); r += 1
        X = sp.csr_matrix((vals, (rows, cols)), shape=(r, 2 * n + 1 + L))
        return X, np.array(y, dtype=float)

    def fit(self, df: pd.DataFrame, as_of=None):
        d = df.dropna(subset=["home_team", "away_team", self.cols[0], self.cols[1]]).copy()
        d["date"] = _to_date(d["date"])
        d = d.dropna(subset=["date"])
        if as_of is not None:
            d = d[d["date"] < pd.Timestamp(as_of)]
        if "league_key" not in d.columns:
            d["league_key"] = d.get("league", "x")
        if len(d) < 30:
            self.fitted = False
            return self
        names = sorted(set(d["home_team"]) | set(d["away_team"]))
        self.teams = {t: i for i, t in enumerate(names)}
        self.leagues = {k: i for i, k in enumerate(sorted(d["league_key"].unique()))}
        ref = d["date"].max()
        age = (ref - d["date"]).dt.days.clip(lower=0).to_numpy(dtype=float)
        w = 0.5 ** (age / self.half_life)
        X, y = self._design(d)
        sw = np.repeat(w, 2)
        reg = _PoissonGLM(alpha=self.alpha, max_iter=1000, tol=1e-6)
        reg.fit(X, y, sample_weight=sw)
        n = len(self.teams)
        self.base = float(reg.intercept_)
        self.att = reg.coef_[:n]
        self.dfn = reg.coef_[n:2 * n]
        self.home_adv = float(reg.coef_[2 * n])
        self.lg = reg.coef_[2 * n + 1:]
        self.n_matches = len(d)
        self.fitted = True
        self._fit_dispersion(d, X, y, sw, reg)
        return self

    def _fit_dispersion(self, d, X, y, sw, reg):
        pass

    def knows(self, team: str) -> bool:
        return self.fitted and team in self.teams

    def lambdas(self, home: str, away: str, league_key: str):
        if not (self.knows(home) and self.knows(away)):
            return None
        li = self.leagues.get(league_key)
        lg = float(self.lg[li]) if li is not None else float(np.mean(self.lg)) if len(self.lg) else 0.0
        h, a = self.teams[home], self.teams[away]
        lh = math.exp(self.base + lg + self.home_adv + self.att[h] + self.dfn[a])
        la = math.exp(self.base + lg + self.att[a] + self.dfn[h])
        return float(np.clip(lh, 0.15, 5.0)), float(np.clip(la, 0.15, 5.0))


class CornerModel(GoalModel):
    """Same structure as the goals model but for corners, with negative-binomial spread."""

    def __init__(self, **kw):
        super().__init__(half_life_days=kw.pop("half_life_days", 365.0), alpha=kw.pop("alpha", 0.005),
                         value_col=("home_corners", "away_corners"))

    def _fit_dispersion(self, d, X, y, sw, reg):
        mu = reg.predict(X)
        resid_var = float(np.average((y - mu) ** 2, weights=sw))
        mean = float(np.average(mu, weights=sw))
        extra = resid_var - mean
        self.dispersion = float(np.clip(mean * mean / extra, 8.0, 300.0)) if extra > 1e-6 else 300.0

    def over_prob(self, home, away, league_key, line: float):
        lam = self.lambdas(home, away, league_key)
        if lam is None:
            return None
        mu = lam[0] + lam[1]
        r = self.dispersion or 100.0
        p = r / (r + mu)
        k = int(math.floor(line))
        return float(1.0 - nbinom.cdf(k, r, p))


def _grid(lh: float, la: float, maxg: int = 12) -> np.ndarray:
    g = np.arange(maxg + 1)
    return np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))


def football_probabilities(lh: float, la: float) -> dict:
    """Every football market, computed exactly from two Poisson rates."""
    G = _grid(lh, la)
    home = float(np.tril(G, -1).sum())      # home goals > away goals (rows = home)
    draw = float(np.trace(G))
    away = float(np.triu(G, 1).sum())
    tot = home + draw + away
    home, draw, away = home / tot, draw / tot, away / tot
    n = G.shape[0]
    sums = np.add.outer(np.arange(n), np.arange(n))
    over = {line: float(G[sums > line].sum() / tot) for line in (0.5, 1.5, 2.5, 3.5)}
    btts = float((1 - math.exp(-lh)) * (1 - math.exp(-la)))
    t15 = lambda lam: 1.0 - math.exp(-lam) * (1.0 + lam)

    # halves are independent Poisson processes
    s = FIRST_HALF_SHARE
    G1 = _grid(lh * s, la * s); G2 = _grid(lh * (1 - s), la * (1 - s))
    h1 = (float(np.tril(G1, -1).sum()), float(np.trace(G1)), float(np.triu(G1, 1).sum()))
    h2 = (float(np.tril(G2, -1).sum()), float(np.trace(G2)), float(np.triu(G2, 1).sum()))
    either_home = 1 - (1 - h1[0]) * (1 - h2[0])
    either_away = 1 - (1 - h1[2]) * (1 - h2[2])
    sums1 = np.add.outer(np.arange(G1.shape[0]), np.arange(G1.shape[0]))
    h1_over05 = float(G1[sums1 > 0.5].sum()); h1_over15 = float(G1[sums1 > 1.5].sum())

    early = {}
    for m in DRAW_AT_MINUTES:
        f = m / 90.0
        k = np.arange(0, 8)
        early[m] = float((poisson.pmf(k, lh * f) * poisson.pmf(k, la * f)).sum())

    return {
        "home": home, "draw": draw, "away": away,
        "over": over, "btts": btts,
        "home_o15": t15(lh), "away_o15": t15(la),
        "either_half": (either_home, either_away),
        "h1_draw": h1[1], "h1_over05": h1_over05, "h1_over15": h1_over15,
        "early_draw": early,
    }


def market_implied_lambdas(p_home: float, p_draw: float, p_away: float, p_over25: float | None = None,
                           p_btts: float | None = None):
    """Find the two Poisson rates that reproduce bookmaker-consensus prices.
    Lets us price every other market for competitions where we have no results data.
    BTTS is optional; when available it helps identify the two scoring rates."""
    from scipy.optimize import minimize

    def loss(x):
        lh, la = math.exp(x[0]), math.exp(x[1])
        pr = football_probabilities(lh, la)
        e = (pr["home"] - p_home) ** 2 + (pr["draw"] - p_draw) ** 2 + (pr["away"] - p_away) ** 2
        if p_over25 is not None:
            e += 2.0 * (pr["over"][2.5] - p_over25) ** 2
        if p_btts is not None:
            e += (pr["btts"] - p_btts) ** 2
        return e

    best = None
    for start in ((0.3, 0.0), (0.0, 0.3), (0.5, 0.5)):
        r = minimize(loss, start, method="Nelder-Mead", options={"xatol": 1e-4, "fatol": 1e-9, "maxiter": 400})
        if best is None or r.fun < best.fun:
            best = r
    return float(np.clip(math.exp(best.x[0]), 0.15, 5.0)), float(np.clip(math.exp(best.x[1]), 0.15, 5.0))


def football_selections(home: str, away: str, pr: dict, corner_probs: dict | None = None) -> list[tuple]:
    """(market, label, probability, price_code) for every football selection we offer.
    price_code links a selection to a bookmaker price: H/D/A, O2.5/U2.5, BTTS_Y/BTTS_N, or None."""
    h, d, a = pr["home"], pr["draw"], pr["away"]
    out = [
        ("1X2", f"{home} Win", h, "H"), ("1X2", "Draw", d, "D"), ("1X2", f"{away} Win", a, "A"),
        ("Double Chance", f"{home} or Draw", h + d, "DC_HD"), ("Double Chance", f"{away} or Draw", a + d, "DC_AD"),
        ("Double Chance", f"{home} or {away}", h + a, "DC_HA"),
        ("Draw No Bet", f"{home} (DNB)", h / (h + a), "DNB_H"), ("Draw No Bet", f"{away} (DNB)", a / (h + a), "DNB_A"),
    ]
    for line, p in pr["over"].items():
        out.append(("Total Goals", f"Over {line}", p, f"O{line}"))
        out.append(("Total Goals", f"Under {line}", 1 - p, f"U{line}"))
    out += [
        ("GG / NG", "GG (both teams score)", pr["btts"], "BTTS_Y"),
        ("GG / NG", "NG (not both score)", 1 - pr["btts"], "BTTS_N"),
        ("Team Goals", f"{home} over 1.5 goals", pr["home_o15"], "O15_H"),
        ("Team Goals", f"{away} over 1.5 goals", pr["away_o15"], "O15_A"),
        ("Win Either Half", f"{home} wins either half", pr["either_half"][0], "WEH_H"),
        ("Win Either Half", f"{away} wins either half", pr["either_half"][1], "WEH_A"),
        ("1st Half", "1H Over 0.5 goals", pr["h1_over05"], "H1_O05"),
        ("1st Half", "1H Over 1.5 goals", pr["h1_over15"], "H1_O15"),
        ("1st Half", "1H Draw", pr["h1_draw"], "H1_D"),
    ]
    for m, p in pr["early_draw"].items():
        out.append((f"Draw at {m} min", f"Level at {m}:00 (incl. 0-0)", p, f"DRAW{m}"))
    for line, p in (corner_probs or {}).items():
        out.append(("Corners", f"Over {line} corners", p, f"COR_O{line}"))
        out.append(("Corners", f"Under {line} corners", 1 - p, f"COR_U{line}"))
    return [(m, l, float(p), c) for m, l, p, c in out]


def backtest_football(df: pd.DataFrame, test_frac: float = 0.2,
                      alphas=(0.001, 0.005, 0.02), half_life: float | None = None,
                      half_lives=(150, 450, 1500, 3000), folds: int = 2) -> dict:
    """Chronological holdout with hyper-parameters selected inside the training period.

    The newest `test_frac` of matches is never used to choose half-life or alpha.
    That distinction matters: selecting on the test set makes the reported accuracy
    look better than it will be on future matches.
    """
    d = df.dropna(subset=["home_team", "away_team", "home_goals", "away_goals"]).copy()
    d["date"] = _to_date(d["date"])
    d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    if "league_key" not in d.columns:
        d["league_key"] = d["league"]
    if len(d) < 100:
        return {}
    cut = int(len(d) * (1 - test_frac))
    train, test = d.iloc[:cut], d.iloc[cut:]
    if len(train) < 30 or test.empty:
        return {}
    grid = (half_life,) if half_life is not None else tuple(half_lives)
    tuned = tune_goal_model(train, folds=folds, half_lives=grid, alphas=alphas) if len(train) >= 300 else {}
    hl = tuned.get("half_life", grid[0])
    alpha = tuned.get("alpha", alphas[0])
    m = GoalModel(half_life_days=hl, alpha=alpha).fit(train)
    base_h = float((train.home_goals > train.away_goals).mean())
    base_d = float((train.home_goals == train.away_goals).mean())
    base_a = 1 - base_h - base_d
    ll = ll_base = over_ll = btts_ll = 0.0
    hits = over_hits = btts_hits = n = 0
    over_actual, btts_actual = [], []
    for r in test.itertuples():
        lam = m.lambdas(r.home_team, r.away_team, r.league_key)
        if lam is None:
            continue
        pr = football_probabilities(*lam)
        res = 0 if r.home_goals > r.away_goals else (1 if r.home_goals == r.away_goals else 2)
        probs = [pr["home"], pr["draw"], pr["away"]]
        over = (r.home_goals + r.away_goals) > 2.5
        btts = r.home_goals > 0 and r.away_goals > 0
        p_over, p_btts = pr["over"][2.5], pr["btts"]
        ll += -math.log(max(1e-9, probs[res]))
        ll_base += -math.log(max(1e-9, [base_h, base_d, base_a][res]))
        over_ll += -math.log(max(1e-9, p_over if over else 1 - p_over))
        btts_ll += -math.log(max(1e-9, p_btts if btts else 1 - p_btts))
        hits += int(int(np.argmax(probs)) == res)
        over_hits += int((p_over > 0.5) == over)
        btts_hits += int((p_btts > 0.5) == btts)
        over_actual.append(over)
        btts_actual.append(btts)
        n += 1
    if n == 0:
        return {}
    ov = float(np.mean(over_actual))
    bt = float(np.mean(btts_actual))
    return {"half_life": hl, "alpha": alpha, "n_test": n, "n_train": len(train),
            "coverage": round(n / len(test), 4), "logloss": ll / n, "logloss_baseline": ll_base / n,
            "logloss_over25": over_ll / n, "logloss_btts": btts_ll / n,
            "acc_1x2": hits / n, "acc_over25": over_hits / n, "acc_btts": btts_hits / n,
            "acc_over25_baseline": max(ov, 1 - ov), "acc_btts_baseline": max(bt, 1 - bt),
            "tuned_on_training_only": bool(tuned)}


def tune_goal_model(df: pd.DataFrame, folds: int = 3,
                    half_lives=(150, 450, 1500, 3000),
                    alphas=(0.001, 0.005, 0.02)) -> dict:
    """Rolling-origin tuning of the goals model. Each fold fits on every earlier block
    and scores 1X2 log-loss on the next block; the best average hyperparameters win.
    Much more honest than the single train/test split used by a one-off backtest."""
    d = df.dropna(subset=["home_team", "away_team", "home_goals", "away_goals"]).copy()
    d["date"] = _to_date(d["date"])
    d = d.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)
    if "league_key" not in d.columns:
        d["league_key"] = d["league"]
    n = len(d)
    if n < 300:
        return {}
    block = max(100, n // (folds + 1))
    scores: dict = {}
    for k in range(1, folds + 1):
        cut = min(n - 1, k * block)
        train, test = d.iloc[:cut], d.iloc[cut:cut + block]
        if len(train) < 100 or len(test) < 30:
            continue
        for hl in half_lives:
            for alpha in alphas:
                m = GoalModel(half_life_days=hl, alpha=alpha).fit(train)
                ll, cnt = 0.0, 0
                for r in test.itertuples():
                    lam = m.lambdas(r.home_team, r.away_team, r.league_key)
                    res = 0 if r.home_goals > r.away_goals else (1 if r.home_goals == r.away_goals else 2)
                    if lam is None:
                        # Every candidate is scored on the same rows. An unseen team
                        # gets a uniform 1X2 loss rather than disappearing from the
                        # validation average and making the model look artificially good.
                        ll += math.log(3.0)
                        cnt += 1
                        continue
                    pr = football_probabilities(*lam)
                    ll += -math.log(max(1e-9, [pr["home"], pr["draw"], pr["away"]][res]))
                    cnt += 1
                if cnt:
                    rec = scores.setdefault((hl, alpha), {"ll": 0.0, "n": 0})
                    rec["ll"] += ll
                    rec["n"] += cnt
    if not scores:
        return {}
    ranked = sorted((v["ll"] / v["n"], hl, alpha) for (hl, alpha), v in scores.items())
    ll, hl, alpha = ranked[0]
    return {"half_life": hl, "alpha": alpha, "logloss": round(ll, 4), "folds": folds,
            "candidates": len(scores),
            "all": [{"half_life": h, "alpha": a, "logloss": round(v["ll"] / v["n"], 4)}
                    for (h, a), v in sorted(scores.items(), key=lambda kv: kv[1]["ll"] / kv[1]["n"])]}


# ══════════════════════════════════════════════════════════════
#  Basketball: margin and total ratings
# ══════════════════════════════════════════════════════════════
class BasketballModel:
    def __init__(self, half_life_days: float = 150.0, alpha: float = 8.0):
        self.half_life, self.alpha = half_life_days, alpha
        self.fitted = False
        self.teams: dict[str, int] = {}

    def fit(self, df: pd.DataFrame):
        d = df.dropna(subset=["home_team", "away_team", "home_pts", "away_pts"]).copy()
        d["date"] = _to_date(d["date"])
        d = d.dropna(subset=["date"])
        if len(d) < 40:
            self.fitted = False
            return self
        names = sorted(set(d["home_team"]) | set(d["away_team"]))
        self.teams = {t: i for i, t in enumerate(names)}
        n, m = len(names), len(d)
        hi = d["home_team"].map(self.teams).to_numpy(); ai = d["away_team"].map(self.teams).to_numpy()
        r = np.arange(m)
        Xm = sp.csr_matrix((np.r_[np.ones(m), -np.ones(m)], (np.r_[r, r], np.r_[hi, ai])), shape=(m, n))
        Xt = sp.csr_matrix((np.ones(2 * m), (np.r_[r, r], np.r_[hi, ai])), shape=(m, n))
        age = (d["date"].max() - d["date"]).dt.days.clip(lower=0).to_numpy(dtype=float)
        w = 0.5 ** (age / self.half_life)
        margin = (d["home_pts"] - d["away_pts"]).to_numpy(dtype=float)
        total = (d["home_pts"] + d["away_pts"]).to_numpy(dtype=float)
        rm = _Ridge(alpha=self.alpha).fit(Xm, margin, sample_weight=w)
        rt = _Ridge(alpha=self.alpha).fit(Xt, total, sample_weight=w)
        self.hca, self.rating = float(rm.intercept_), rm.coef_
        self.base_total, self.tot = float(rt.intercept_), rt.coef_
        self.sd_margin = float(np.sqrt(np.average((margin - rm.predict(Xm)) ** 2, weights=w)))
        self.sd_total = float(np.sqrt(np.average((total - rt.predict(Xt)) ** 2, weights=w)))
        self.n_games = m
        self.fitted = True
        return self

    def knows(self, t: str) -> bool:
        return self.fitted and t in self.teams

    def predict(self, home: str, away: str):
        if not (self.knows(home) and self.knows(away)):
            return None
        h, a = self.teams[home], self.teams[away]
        return {
            "margin": self.hca + self.rating[h] - self.rating[a],
            "total": self.base_total + self.tot[h] + self.tot[a],
            "sd_margin": self.sd_margin, "sd_total": self.sd_total,
        }


def basketball_selections(home: str, away: str, pred: dict, total_line: float | None = None) -> list[tuple]:
    mu, sd = pred["margin"], pred["sd_margin"]
    p_home = float(norm.cdf(mu / sd))
    out = [("Moneyline", f"{home} Win", p_home, "H"), ("Moneyline", f"{away} Win", 1 - p_home, "A")]
    # the safest handicap line per side whose cover probability is still >= 60%
    for side, name, sign in (("home", home, 1), ("away", away, -1)):
        best = None
        for line in np.arange(-20.5, 20.6, 1.0):          # handicap applied to this side
            p = float(norm.cdf((sign * mu + line) / sd))
            if p >= 0.60 and (best is None or abs(p - 0.68) < abs(best[1] - 0.68)):
                best = (line, p)
        if best and best[0] != 0:
            out.append(("Handicap", f"{name} {best[0]:+.1f}", best[1], f"AH_{side}_{best[0]:+.1f}"))
    line = total_line if total_line else round(pred["total"] * 2) / 2.0
    p_over = float(1 - norm.cdf((line - pred["total"]) / pred["sd_total"]))
    out += [("Total Points", f"Over {line}", p_over, f"O{line}"), ("Total Points", f"Under {line}", 1 - p_over, f"U{line}")]
    return out


# ══════════════════════════════════════════════════════════════
#  Tennis: Elo with a ranking-points prior
# ══════════════════════════════════════════════════════════════
def elo_from_points(points: float) -> float:
    """Prior rating from ATP/WTA ranking points (rank 1 vs rank 100 ~ 86%)."""
    return 1500.0 + 300.0 * math.log10(max(50.0, float(points)) / 1000.0)


def elo_win_prob(ra: float, rb: float) -> float:
    return 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))


def elo_update(ra: float, na: int, rb: float, nb: int, a_won: bool) -> tuple[float, float]:
    ea = elo_win_prob(ra, rb)
    ka = 250.0 / ((na + 5) ** 0.4)
    kb = 250.0 / ((nb + 5) ** 0.4)
    sa = 1.0 if a_won else 0.0
    return ra + ka * (sa - ea), rb + kb * ((1 - sa) - (1 - ea))


def set_prob_from_match(p_match: float, best_of: int = 3) -> float:
    """Invert the best-of-N formula: which per-set win probability gives this match probability?"""
    need = best_of // 2 + 1
    def match_p(p):
        q = 1 - p
        return sum(math.comb(need - 1 + k, k) * p ** need * q ** k for k in range(need))
    lo, hi = 0.001, 0.999
    for _ in range(60):
        mid = (lo + hi) / 2
        if match_p(mid) < p_match:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def tennis_selections(a: str, b: str, p_match: float, best_of: int = 3) -> list[tuple]:
    p = set_prob_from_match(p_match, best_of)
    q = 1 - p
    need = best_of // 2 + 1
    # straight sets
    straight_a, straight_b = p ** need, q ** need
    out = [("Match Winner", f"{a} to win", p_match, "H"), ("Match Winner", f"{b} to win", 1 - p_match, "A"),
           ("Sets", f"{a} wins at least one set", 1 - straight_b, "SET_A1"),
           ("Sets", f"{b} wins at least one set", 1 - straight_a, "SET_B1")]
    if best_of == 3:
        p3 = 2 * p * q
        out += [("Sets", "Over 2.5 sets (goes to 3)", p3, "O2.5"), ("Sets", "Under 2.5 sets (straight sets)", 1 - p3, "U2.5")]
    else:
        p4 = 3 * p ** 3 * q + 3 * q ** 3 * p
        p5 = 6 * p ** 3 * q ** 2 + 6 * q ** 3 * p ** 2
        out += [("Sets", "Over 3.5 sets", p4 + p5, "O3.5"), ("Sets", "Under 3.5 sets", 1 - p4 - p5, "U3.5")]
    return [(m, l, float(x), c) for m, l, x, c in out]
