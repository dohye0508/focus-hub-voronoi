"""이동형 청소년쉼터 배치 모델: 취약지수(CVI) 학습과 배치 방법 비교

사용법 (저장소 루트에서):  python scripts/shelter_model.py

data/raw, data/spatial 의 원본 공공데이터를 읽어
  1) 지역명 표기를 하나로 맞추고 (강원·전북 특별자치도 개명, 일반구가 있는 시, 세종, 군위)
  2) 로지스틱 회귀로 취약지수를 구한 뒤
  3) 인구순 / 최대 커버리지 / p-median 배치를 비교한다.
결과는 results/ 에 저장하고, 웹 지도가 읽는 public/data/cells.json 의 값도 함께 갱신한다.

예전 cells.json 은 지역명이 맞지 않아 47개 지역의 청소년 인구가 0으로 들어가 있었다.
"""
import ast
import json
import math
import os
import re
import struct
import sys

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import MinMaxScaler

sys.stdout.reconfigure(encoding="utf-8")
BASE = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = BASE + "/results/"
os.makedirs(OUT, exist_ok=True)
RAW = BASE + "/data/raw/"

SIDO_FIX = {"강원특별자치도": "강원도", "전북특별자치도": "전라북도"}


def norm_key(sido, sgg):
    """원본마다 다른 지역 표기를 '시도 시군구' 한 가지로 맞춘다."""
    sido = SIDO_FIX.get(str(sido).strip(), str(sido).strip())
    sgg = str(sgg).strip()
    if sido == "세종특별자치시":
        return "세종특별자치시 세종시"
    sgg = sgg.split()[0] if sgg and sgg != "nan" else ""
    if sido == "대구광역시" and sgg == "군위군":  # 2023년 대구 편입, 좌표표는 경북 기준
        sido = "경상북도"
    return f"{sido} {sgg}"


def load_coords():
    src = open(BASE + "/scripts/data_loader.py", encoding="utf-8").read()
    fn = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "get_coords"][0]
    ns = {}
    exec(compile(ast.Module([fn], []), "get_coords", "exec"), ns)
    c = ns["get_coords"]()
    c.pop("충청남도 세종시", None)  # 세종특별자치시 세종시와 중복
    return c


def load_academies():
    df = pd.read_csv(RAW + "학원교습소정보_2026년04월30일기준.csv", encoding="cp949", usecols=["등록상태명", "도로명주소"], dtype=str)
    df = df[df["등록상태명"] == "개원"]
    tok = df["도로명주소"].astype(str).str.split()
    key = [norm_key(t[0], t[1] if len(t) > 1 else "") if len(t) else "" for t in tok]
    return pd.Series(key).value_counts().to_dict(), len(df)


def load_stress():
    df = pd.read_excel(RAW + "시·군·구별_스트레스_인지율_20260515193518.xlsx", header=None)
    df[0] = df[0].ffill()
    df[1] = df[1].ffill()
    out = {}
    for _, r in df.iloc[2:].iterrows():
        if str(r.iloc[1]) == "소계":
            continue
        if str(r.iloc[2]) != "소계":  # 일반구 행은 건너뛰고 시 전체 값만 쓴다
            continue
        try:
            out[norm_key(r.iloc[0], r.iloc[1])] = float(r.iloc[4])
        except (TypeError, ValueError):
            pass
    return out


def load_population():
    df = pd.read_csv(RAW + "행정안전부_지역별(행정동) 성별 연령별 주민등록 인구수_20260430.csv",
                     encoding="cp949", low_memory=False)
    cols = [c for c in df.columns if re.fullmatch(r"(9|1[0-9]|2[0-4])세(남자|여자)", str(c))]
    assert len(cols) == 32, len(cols)
    yp = df[cols].apply(lambda s: pd.to_numeric(s.astype(str).str.replace(",", ""), errors="coerce")).sum(axis=1)
    key = [norm_key(a, b) for a, b in zip(df["시도명"], df["시군구명"])]
    return yp.groupby(key).sum().to_dict()


def load_shelters():
    b = open(BASE + "/data/spatial/전국+청소년쉼터+현황/Youth shelter.dbf", "rb").read()
    n, hl, rl = struct.unpack("<IHH", b[4:12])
    out = []
    for i in range(n):
        r = b[hl + i * rl: hl + (i + 1) * rl]
        f = [r[1 + k * 254: 1 + (k + 1) * 254].decode("cp949", "replace").strip() for k in range(12)]
        out.append(dict(lon=float(f[0]), lat=float(f[1]), sido=f[6], sgg=f[7], kind=f[8], name=f[9]))
    return out


def hav(la1, lo1, la2, lo2):
    la1, lo1, la2, lo2 = map(math.radians, (la1, lo1, la2, lo2))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


# ── 1. 데이터 결합 ─────────────────────────────────────────────
coords = load_coords()
acad, n_acad = load_academies()
stress = load_stress()
pop = load_population()
shelters = load_shelters()
fixed = [s for s in shelters if "이동" not in s["kind"]]
mobile = [s for s in shelters if "이동" in s["kind"]]

regions = list(coords)
df = pd.DataFrame({
    "region": regions,
    "lat": [coords[r][0] for r in regions],
    "lon": [coords[r][1] for r in regions],
    "academy": [acad.get(r, 0) for r in regions],
    "stress": [stress.get(r, np.nan) for r in regions],
    "pop": [pop.get(r, 0) for r in regions],
})
print(f"지역 {len(df)}개 / 개원 학원 {n_acad:,}곳 / 쉼터 {len(shelters)}곳(고정 {len(fixed)}, 이동 {len(mobile)})")
print("인구 0:", df[df["pop"] == 0]["region"].tolist())
print("학원 0:", df[df["academy"] == 0]["region"].tolist())
print("스트레스 결측:", df[df["stress"].isna()]["region"].tolist())
df["stress"] = df["stress"].fillna(df["stress"].mean())
print(f"9~24세 인구 합계 {int(df['pop'].sum()):,}명")

# 쉼터 보유 여부: 쉼터 데이터에 적힌 시도·시군구 이름으로 판단한다
# (저장소 코드는 '가장 가까운 지역 중심'에 배정했는데, 면적이 넓은 시에서는 옆 지역으로 잘못 붙는다)
SIDO_FULL = {"서울": "서울특별시", "부산": "부산광역시", "대구": "대구광역시", "인천": "인천광역시",
             "광주": "광주광역시", "대전": "대전광역시", "울산": "울산광역시", "세종": "세종특별자치시",
             "경기": "경기도", "강원": "강원도", "충북": "충청북도", "충남": "충청남도", "전북": "전라북도",
             "전남": "전라남도", "경북": "경상북도", "경남": "경상남도", "제주": "제주특별자치도"}
df["has_shelter"] = 0
idx = {r: i for i, r in enumerate(regions)}
miss = []
for s in shelters:
    sgg = s["sgg"].split()[0] if s["sgg"] else ""
    if sgg == "남양주":
        sgg = "남양주시"
    k = norm_key(SIDO_FULL.get(s["sido"], s["sido"]), sgg)
    if k in idx:
        df.at[idx[k], "has_shelter"] = 1
    else:
        miss.append((k, s["name"]))
print("지역 매칭 실패 쉼터:", miss)
print(f"쉼터가 있는 지역 {int(df['has_shelter'].sum())}개")

# ── 2. 로지스틱 회귀로 취약지수(CVI) 산출 ───────────────────────
X = MinMaxScaler().fit_transform(df[["academy", "stress", "pop"]])
y = df["has_shelter"].values
model = LogisticRegression(class_weight="balanced", random_state=42).fit(X, y)
b1, b2, b3 = model.coef_[0]
b0 = model.intercept_[0]
tot = abs(b1) + abs(b2) + abs(b3)
print(f"\nβ0={b0:.3f}  β_학원={b1:.3f}  β_스트레스={b2:.3f}  β_인구={b3:.3f}")
print(f"비중  학원 {abs(b1)/tot:.2f} / 스트레스 {abs(b2)/tot:.2f} / 인구 {abs(b3)/tot:.2f}")
pred = model.predict(X)
tp = int(((pred == 1) & (y == 1)).sum()); fp = int(((pred == 1) & (y == 0)).sum())
fn = int(((pred == 0) & (y == 1)).sum()); tn = int(((pred == 0) & (y == 0)).sum())
print(f"정확도 {(tp+tn)/len(y):.3f}  정밀도 {tp/max(tp+fp,1):.3f}  재현율 {tp/max(tp+fn,1):.3f}  (TP {tp} FP {fp} FN {fn} TN {tn})")
print("상관계수(학원, 인구):", round(float(np.corrcoef(X[:, 0], X[:, 2])[0, 1]), 3))
df["cvi"] = model.predict_proba(X)[:, 1]
und = df[df["has_shelter"] == 0].sort_values("cvi", ascending=False)
print("쉼터 없는 지역 중 CVI 상위:")
print(und[["region", "cvi", "pop", "academy"]].head(8).to_string(index=False))

# ── 3. 배치 전략 비교 ─────────────────────────────────────────
n = len(df)
lat, lon = df["lat"].values, df["lon"].values
w = (df["cvi"] * df["pop"]).values
W = w.sum()
d0 = np.array([min(hav(lat[i], lon[i], s["lat"], s["lon"]) for s in fixed) for i in range(n)])
D = np.array([[hav(lat[i], lon[i], lat[j], lon[j]) for j in range(n)] for i in range(n)])
land = np.array([r != "경상북도 울릉군" for r in regions])  # 버스가 갈 수 없는 섬은 최대 거리 계산에서 제외


def met(sel):
    d = d0.copy()
    for j in sel:
        d = np.minimum(d, D[:, j])
    return float((w * d).sum() / W), float(d[land].max()), float(w[d <= 10].sum() / W * 100)


def by_population(p):
    return list(np.argsort(-df["pop"].values)[:p])


def max_cover(p, R=10.0):
    sel, covered = [], d0 <= R
    for _ in range(p):
        gain = [(w[(~covered) & (D[:, j] <= R)].sum() if j not in sel else -1) for j in range(n)]
        j = int(np.argmax(gain)); sel.append(j); covered = covered | (D[:, j] <= R)
    return sel


def p_median(p, lam=0.0):
    def f(s):
        m = met(s)
        return (1 - lam) * m[0] + lam * m[1]
    sel = []
    for _ in range(p):  # 탐욕 선택
        sel.append(min((j for j in range(n) if j not in sel), key=lambda j: f(sel + [j])))
    improved = True
    while improved:  # 교환 탐색 (Teitz-Bart)
        improved = False; cur = f(sel)
        for a in range(p):
            for j in range(n):
                if j in sel:
                    continue
                t = sel[:a] + [j] + sel[a + 1:]; c = f(t)
                if c < cur - 1e-9:
                    sel, cur, improved = t, c, True
    return sel


def show(name, sel):
    m = met(sel)
    print(f"{name:<22} 평균 {m[0]:.2f}km  최대 {m[1]:.1f}km  10km이내 {m[2]:.1f}%  | " + ", ".join(regions[j] for j in sel))
    return m


print("\n[기준선] 고정형 쉼터만 있을 때")
base = show("기준선", [])
print("쉼터에서 먼 지역:", [(regions[i], round(float(d0[i]), 1)) for i in np.argsort(-d0)[:6]])
print("수요×거리 상위:", [(regions[i], round(float(d0[i]), 1), int(w[i])) for i in np.argsort(-(w * d0))[:8]])
print("인천:", [(r, round(float(df.at[i, 'cvi']), 2), int(df.at[i, 'pop']), round(float(d0[i]), 1)) for i, r in enumerate(regions) if r.startswith("인천")])

out = {"base": base}
for p in (5, 10, 14):
    print(f"\n[버스 {p}대]")
    out[f"A_{p}"] = show("A 청소년 인구순", by_population(p))
    out[f"B_{p}"] = show("B 최대 커버리지(10km)", max_cover(p))
    for lam in (0.0, 0.05, 0.1, 0.2, 0.3):
        out[f"C_{p}_{lam}"] = show(f"C p-median λ={lam}", p_median(p, lam))
print("\n[대수별 평균 거리, λ=0]")
for p in (1, 2, 4, 6, 8, 10, 14, 20):
    m = met(p_median(p, 0.0)); print(p, round(m[0], 2), round(m[2], 1))

json.dump({k: [round(x, 3) for x in v] for k, v in out.items()}, open(OUT + "model_results.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
df.to_csv(OUT + "regions_cvi.csv", index=False, encoding="utf-8-sig")
json.dump({"b0": float(b0), "b_academy": float(b1), "b_stress": float(b2), "b_population": float(b3),
           "share": {"academy": abs(b1) / tot, "stress": abs(b2) / tot, "population": abs(b3) / tot},
           "accuracy": (tp + tn) / len(y), "n_regions": int(n), "n_regions_with_shelter": int(y.sum()),
           "top_underserved": und["region"].head(5).tolist()},
          open(OUT + "coeffs.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

# ── 4. 웹 지도 데이터 갱신 ───────────────────────────────────────
# 보로노이 칸의 모양(geometry)은 그대로 두고 값만 바꾼다. lat/lng 는 거리 계산에 쓰는 지역 대표점이다.
cells_path = BASE + "/public/data/cells.json"
cells = json.load(open(cells_path, encoding="utf-8"))
row = {r: i for i, r in enumerate(regions)}
ALIAS = {"충청남도 세종시": "세종특별자치시 세종시"}  # 좌표표에 세종이 두 번 들어 있다
for ft in cells["features"]:
    pr = ft["properties"]
    key = ALIAS.get(pr["region"], pr["region"])
    i = row[key]
    pr.update(cvi=round(float(df.at[i, "cvi"]), 6), population=int(df.at[i, "pop"]), academy=int(df.at[i, "academy"]),
              stress=round(float(df.at[i, "stress"]), 1), has_shelter=int(df.at[i, "has_shelter"]),
              lat=float(lat[i]), lng=float(lon[i]))
    if pr["region"] in ALIAS:
        pr["alias_of"] = ALIAS[pr["region"]]  # 계산에서는 한 번만 센다
    else:
        pr.pop("alias_of", None)
json.dump(cells, open(cells_path, "w", encoding="utf-8"), ensure_ascii=False)
print(f"\ncells.json 갱신: {len(cells['features'])}칸, 인구 0인 칸 {sum(1 for f in cells['features'] if f['properties']['population'] == 0)}개")
