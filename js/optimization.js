// 이동형 쉼터 배치 계산 (p-median)
//
// 지역 i 의 수요   w_i = 취약지수(CVI_i) × 9~24세 인구(N_i)
// 평균 거리        d̄(F) = Σ w_i · (가장 가까운 쉼터까지 거리) / Σ w_i
// 목적함수         J_λ(F) = (1 − λ) · d̄(F) + λ · d_max(F)
//
// 215개 시군구 가운데 버스를 세울 p곳(F)을 고른다. 모든 조합을 따져 볼 수 없으므로
//   1) 목적함수를 가장 많이 줄이는 곳부터 하나씩 넣고 (탐욕 선택)
//   2) 고른 곳 하나를 다른 후보와 바꿔 값이 줄면 교체하는 일을 더 줄지 않을 때까지 되풀이한다 (교환 탐색).
// scripts/shelter_model.py 와 같은 순서로 계산하므로 같은 결과가 나온다.
const OptModule = (function() {

    const NO_BUS_REGIONS = new Set(['경상북도 울릉군']); // 버스가 갈 수 없는 섬: 후보와 최대 거리에서 제외
    const COVER_KM = 10;
    const MAX_PASSES = 30;

    // 하버사인 공식: 위도·경도로 구면 위 두 점 사이의 거리(km)를 구한다
    function calcDistKm(lat1, lon1, lat2, lon2) {
        const R = 6371;
        const dLat = (lat2 - lat1) * Math.PI / 180;
        const dLon = (lon2 - lon1) * Math.PI / 180;
        const a = Math.sin(dLat/2) * Math.sin(dLat/2) +
                  Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
                  Math.sin(dLon/2) * Math.sin(dLon/2);
        const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1-a));
        return R * c;
    }

    // 거리 행렬은 한 번만 만들어 두고 슬라이더를 움직일 때마다 다시 쓴다
    let cache = null;
    function prepare(cellsData, sheltersData) {
        if (cache && cache.cellsData === cellsData && cache.sheltersData === sheltersData) return cache;

        const points = cellsData
            .filter(f => !f.properties.alias_of)
            .map(f => {
                const pr = f.properties;
                return {
                    lat: pr.lat !== undefined ? pr.lat : pr.centroid[1],
                    lng: pr.lng !== undefined ? pr.lng : pr.centroid[0],
                    cvi: pr.cvi,
                    population: pr.population,
                    region: pr.region,
                    w: pr.cvi * pr.population,
                    land: !NO_BUS_REGIONS.has(pr.region)
                };
            });

        // 기준선은 고정형 쉼터만 센다 (이동형은 지금 다시 배치하려는 대상이다)
        const fixed = sheltersData
            .filter(f => f.properties.is_mobile !== true)
            .map(f => ({ lat: f.geometry.coordinates[1], lng: f.geometry.coordinates[0] }));

        const n = points.length;
        const d0 = new Float64Array(n);
        const D = [];
        let W = 0;
        for (let i = 0; i < n; i++) {
            let m = Infinity;
            for (const s of fixed) {
                const d = calcDistKm(points[i].lat, points[i].lng, s.lat, s.lng);
                if (d < m) m = d;
            }
            d0[i] = m;
            W += points[i].w;
            const row = new Float64Array(n);
            for (let j = 0; j < n; j++) {
                row[j] = calcDistKm(points[i].lat, points[i].lng, points[j].lat, points[j].lng);
            }
            D.push(row);
        }

        cache = { cellsData, sheltersData, points, n, d0, D, W, solved: {} };
        return cache;
    }

    function distAfter(prep, sel, skip) {
        const d = Float64Array.from(prep.d0);
        for (let a = 0; a < sel.length; a++) {
            if (a === skip) continue;
            const col = sel[a];
            for (let i = 0; i < prep.n; i++) {
                const v = prep.D[i][col];
                if (v < d[i]) d[i] = v;
            }
        }
        return d;
    }

    // base 에 후보 j 를 더했을 때의 목적함수 값 (j < 0 이면 base 그대로)
    function objective(prep, base, j, lambda) {
        let sum = 0, mx = 0;
        for (let i = 0; i < prep.n; i++) {
            let d = base[i];
            if (j >= 0) {
                const v = prep.D[i][j];
                if (v < d) d = v;
            }
            sum += prep.points[i].w * d;
            if (prep.points[i].land && d > mx) mx = d;
        }
        return (1 - lambda) * (sum / prep.W) + lambda * mx;
    }

    function solve(prep, p, lambda) {
        const key = p + '|' + lambda;
        if (prep.solved[key]) return prep.solved[key];

        const n = prep.n;
        const candidates = [];
        for (let j = 0; j < n; j++) if (prep.points[j].land) candidates.push(j);
        p = Math.min(p, candidates.length);

        // 1) 탐욕 선택
        const sel = [];
        for (let k = 0; k < p; k++) {
            const base = distAfter(prep, sel, -1);
            let best = -1, bestVal = Infinity;
            for (const j of candidates) {
                if (sel.includes(j)) continue;
                const v = objective(prep, base, j, lambda);
                if (v < bestVal) { bestVal = v; best = j; }
            }
            sel.push(best);
        }

        // 2) 교환 탐색
        let cur = objective(prep, distAfter(prep, sel, -1), -1, lambda);
        for (let pass = 0; pass < MAX_PASSES; pass++) {
            let improved = false;
            for (let a = 0; a < p; a++) {
                const base = distAfter(prep, sel, a); // a번째 버스를 뺀 상태
                for (const j of candidates) {
                    if (sel.includes(j)) continue;
                    const v = objective(prep, base, j, lambda);
                    if (v < cur - 1e-9) { sel[a] = j; cur = v; improved = true; }
                }
            }
            if (!improved) break;
        }

        prep.solved[key] = sel;
        return sel;
    }

    function summarize(prep, sel) {
        const d = distAfter(prep, sel, -1);
        let sum = 0, within = 0;
        const far = [];
        for (let i = 0; i < prep.n; i++) {
            const pt = prep.points[i];
            sum += pt.w * d[i];
            if (d[i] <= COVER_KM) within += pt.w;
            if (pt.land) far.push({ region: pt.region, dist: d[i] });
        }
        far.sort((a, b) => b.dist - a.dist);
        return {
            meanDistance: sum / prep.W,          // 수요 가중 평균 거리 (km)
            within10: within / prep.W * 100,     // 10 km 안에 쉼터가 있는 수요의 비율 (%)
            maxDistance: far[0].dist,            // 쉼터에서 가장 먼 지역까지의 거리 (km)
            farRegions: far.slice(0, 3),
            dist: d
        };
    }

    return {
        runOptimization: function(cellsData, sheltersData, p, lambda) {
            const prep = prepare(cellsData, sheltersData);
            const sel = solve(prep, p, lambda);
            const result = summarize(prep, sel);
            const base = summarize(prep, []);

            const centers = sel.map(j => ({
                lat: prep.points[j].lat,
                lng: prep.points[j].lng,
                region: prep.points[j].region,
                assignedCells: [],
                totalPopulation: 0
            }));

            // 새 버스가 기존 쉼터보다 가까운 지역을 그 버스의 담당 지역으로 묶는다
            for (let i = 0; i < prep.n; i++) {
                let best = -1, bestD = prep.d0[i];
                sel.forEach((j, idx) => {
                    if (prep.D[i][j] < bestD) { bestD = prep.D[i][j]; best = idx; }
                });
                if (best !== -1) {
                    centers[best].assignedCells.push(prep.points[i]);
                    centers[best].totalPopulation += prep.points[i].population;
                }
            }

            return {
                centers: centers,
                meanDistance: result.meanDistance,
                within10: result.within10,
                maxDistance: result.maxDistance,
                farRegions: result.farRegions,
                base: {
                    meanDistance: base.meanDistance,
                    within10: base.within10,
                    maxDistance: base.maxDistance
                }
            };
        },
        calcDistKm
    };
})();

if (typeof module !== 'undefined') module.exports = OptModule;
