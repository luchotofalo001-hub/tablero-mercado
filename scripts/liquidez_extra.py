"""Fuentes y secciones extra del Indicador de Liquidez (M2 global, H.8, FRED, curvas, agenda)."""
from __future__ import annotations
import io, os, sys, time, zipfile, re, datetime as dt
import numpy as np, pandas as pd, requests

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
      "Accept": "text/csv,application/json,*/*"}
log = lambda *a: print(*a, file=sys.stderr)

# Tipo de cambio fijo (promedio 2024) para sumar M2 en USD sin efecto cambiario
FX_FIJO = {"EUR": 1.082, "JPY": 151.4, "CNY": 7.19}

# ---------- FRED (CSV sin clave, con reintentos; o API si hay FRED_API_KEY) ----------
_FRED_BUDGET = {"t0": None, "fails": 0}

def fred(sid, start="2010-01-01", budget_s=150):
    if os.environ.get("FRED_SKIP"):
        return None
    key = os.environ.get("FRED_API_KEY")
    if key:
        try:
            r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                             params={"series_id": sid, "api_key": key, "file_type": "json",
                                     "observation_start": start}, headers=UA, timeout=30)
            r.raise_for_status()
            rows = [(o["date"], float(o["value"])) for o in r.json().get("observations", [])
                    if o.get("value") not in (None, "", ".")]
            if rows:
                s = pd.Series({pd.Timestamp(d): v for d, v in rows}).sort_index()
                log("fred api", sid, "n", len(s), "last", s.index[-1].date(), s.iloc[-1])
                return s
        except Exception as ex:
            log("fred api fail", sid, type(ex).__name__)
    if _FRED_BUDGET["t0"] is None:
        _FRED_BUDGET["t0"] = time.time()
    for intento in range(3):
        if time.time() - _FRED_BUDGET["t0"] > budget_s or _FRED_BUDGET["fails"] >= 4:
            log("fred csv", sid, "omitido (sin presupuesto de tiempo)")
            return None
        try:
            r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                             params={"id": sid, "cosd": start}, headers=UA, timeout=(10, 40))
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            s = pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").values,
                          index=pd.to_datetime(df.iloc[:, 0], errors="coerce")).dropna().sort_index()
            if len(s):
                log("fred csv", sid, "n", len(s), "last", s.index[-1].date(), s.iloc[-1])
                return s
        except Exception as ex:
            _FRED_BUDGET["fails"] += 1
            log("fred csv", sid, "intento", intento + 1, type(ex).__name__, str(ex)[:120])
            time.sleep(3 * (intento + 1))
    return None

# ---------- M2 global ----------
def ecb_m2():
    url = ("https://data-api.ecb.europa.eu/service/data/BSI/M.U2.Y.V.M20.X.1.U2.2300.Z01.E"
           "?format=csvdata&startPeriod=2009-01")
    df = pd.read_csv(io.StringIO(requests.get(url, headers=UA, timeout=40).text))
    s = pd.Series(df["OBS_VALUE"].astype(float).values,
                  index=pd.to_datetime(df["TIME_PERIOD"]) + pd.offsets.MonthEnd(0)).sort_index()
    log("ecb m2 EUR mm n", len(s), "last", s.index[-1].date(), s.iloc[-1])
    return s  # millones EUR

def boj_m2():
    url = ("https://www.stat-search.boj.or.jp/api/v1/getDataCode?format=json&lang=en&db=MD02"
           "&startDate=200901&code=MAM1NAM2M2MO")
    v = requests.get(url, headers=UA, timeout=40).json()["RESULTSET"][0]["VALUES"]
    idx = pd.to_datetime([str(d) for d in v["SURVEY_DATES"]], format="%Y%m") + pd.offsets.MonthEnd(0)
    s = pd.Series([float(x) if x not in (None, "") else np.nan for x in v["VALUES"]], index=idx).dropna()
    log("boj m2 100M JPY n", len(s), "last", s.index[-1].date(), s.iloc[-1])
    return s  # 100 millones de yenes

def china_m2():
    url = "https://api.db.nomics.world/v22/series/NBS/M_A0D01/A0D0101?observations=1&format=json"
    d = requests.get(url, headers=UA, timeout=40).json()["series"]["docs"][0]
    s = pd.Series([np.nan if x in (None, "NA") else float(x) for x in d["value"]],
                  index=pd.to_datetime(d["period"]) + pd.offsets.MonthEnd(0)).dropna()
    log("china m2 100M CNY n", len(s), "last", s.index[-1].date(), s.iloc[-1])
    return s  # 100 millones de yuanes

def m2_global(us_bn):
    """Suma mensual en miles de millones USD a TC fijo. Devuelve (serie, componentes usados, nota)."""
    comps = {}
    if us_bn is not None:
        comps["EE.UU."] = us_bn.resample("ME").mean()
    try:
        comps["zona euro"] = ecb_m2() / 1000.0 * FX_FIJO["EUR"]
    except Exception as ex:
        log("ecb fail", ex)
    try:
        comps["Japón"] = boj_m2() * 0.1 / FX_FIJO["JPY"]
    except Exception as ex:
        log("boj fail", ex)
    nota = None
    try:
        cn = china_m2() * 0.1 / FX_FIJO["CNY"]
        lag = (pd.Timestamp.today() - cn.index[-1]).days
        if lag <= 120:
            comps["China"] = cn
        else:
            nota = f"China sin dato fresco (último {cn.index[-1]:%m-%Y}); queda fuera"
    except Exception as ex:
        log("china fail", ex); nota = "China sin dato (fuente caída)"
    if not comps:
        return None, [], nota
    df = pd.DataFrame(comps).loc["2009-12-31":]
    df = df.dropna(how="any")  # solo meses con todos los componentes (sin quiebres de nivel)
    s = df.sum(axis=1)
    s.name = "m2_global_bn"
    s.attrs["last_obs"] = s.index[-1]
    log("m2 global bn", list(comps), "last", s.index[-1].date(), round(s.iloc[-1], 1))
    return s, list(comps), nota

# ---------- H.8: activos de los bancos comerciales ----------
def fed_h8_activos(iter_series, download):
    path = "/tmp/fed/FRB_H8.zip"
    if not os.path.exists(path) or time.time() - os.path.getmtime(path) > 6 * 3600:
        download("H8", path)
    for name, attr, desc, obs in iter_series(path, "H8_data.xml",
                                             lambda a: a.get("SERIES_NAME") == "B1151NCBD"):
        s = pd.Series({pd.Timestamp(d): v / 1000.0 for d, v in obs}).sort_index()  # mill → bn
        log("h8 activos bancos bn n", len(s), "last", s.index[-1].date(), round(s.iloc[-1], 1))
        return s
    return None

# ---------- Curvas del Tesoro ----------
MESES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
def _my(t): return f"{MESES[t.month-1]}-{t.year}"

def tesoro_tasas(desde=2021):
    frames = []
    for y in range(desde, dt.date.today().year + 1):
        url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
               f"daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve"
               f"&field_tdr_date_value={y}&page&_format=csv")
        try:
            frames.append(pd.read_csv(io.StringIO(requests.get(url, headers=UA, timeout=40).text)))
        except Exception as ex:
            log("tesoro", y, ex)
    df = pd.concat(frames)
    df["Date"] = pd.to_datetime(df["Date"], format="%m/%d/%Y")
    return df.set_index("Date").sort_index()

def curvas_tesoro():
    df = tesoro_tasas()
    cols = {"3m": "3 Mo", "2y": "2 Yr", "5y": "5 Yr", "10y": "10 Yr", "30y": "30 Yr"}
    d = pd.DataFrame({k: pd.to_numeric(df[v], errors="coerce") for k, v in cols.items()}).dropna()
    w = d.resample("W-FRI").last().dropna()
    last_day = d.index[-1]
    w.index = w.index[:-1].append(pd.DatetimeIndex([min(w.index[-1], last_day)]))
    defs = [("2s5s", "5y", "2y"), ("2s10s", "10y", "2y"), ("3m10y", "10y", "3m"),
            ("5s30s", "30y", "5y"), ("10s30s", "30y", "10y")]
    out = []
    for nom, a, b in defs:
        s = ((w[a] - w[b]) * 100).round(0)
        lvl = int(s.iloc[-1])
        neg = s < 0
        # rachas
        runs, start = [], s.index[0]
        for i in range(1, len(s)):
            if neg.iloc[i] != neg.iloc[i-1]:
                runs.append((neg.iloc[i-1], start, s.index[i-1])); start = s.index[i]
        runs.append((neg.iloc[-1], start, s.index[-1]))
        cur_neg, cur_ini, _ = runs[-1]
        largas = sorted([r for r in runs[:-1] if r[0] and (r[2] - r[1]).days >= 26 * 7],
                        key=lambda r: (r[2] - r[1]).days)
        def desc_inv(r):
            semanas = int((r[2] - r[1]).days / 7) + 1
            mn = int(s.loc[r[1]:r[2]].min())
            return f"{_my(r[1])} a {_my(r[2])} ({semanas} semanas, mínimo {mn} pb)"
        if cur_neg:
            if (s.index[-1] - cur_ini).days <= 7:
                txt = f"Se invirtió esta semana ({last_day.day}-{MESES[last_day.month-1]})."
            else:
                txt = f"Invertida desde {_my(cur_ini)}."
            if largas:
                txt += f" La inversión larga anterior fue de {desc_inv(largas[-1])}."
        else:
            txt = f"Positiva desde {_my(cur_ini)}."
            if largas:
                txt += f" Estuvo invertida de {desc_inv(largas[-1])}."
        out.append({"spread": nom, "nivel_pb": lvl,
                    "chg_1s": int(s.iloc[-1] - s.iloc[-2]), "chg_13s": int(s.iloc[-1] - s.iloc[-14]),
                    "estado": txt, "invertida": bool(cur_neg)})
    r = d.iloc[-1]
    return {"fecha": last_day.strftime("%Y-%m-%d"), "spreads": out,
            "tasas": {k: float(r[k]) for k in cols},
            "fuente": "U.S. Treasury · Daily Treasury Par Yield Curve Rates (cierres de viernes)"}

# ---------- Agenda de liquidez ----------
def tga_dts():
    """Saldo de cierre de la TGA (Daily Treasury Statement), miles de millones USD."""
    url = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
           "?filter=account_type:eq:Treasury%20General%20Account%20(TGA)%20Closing%20Balance"
           "&sort=-record_date&page[size]=1&fields=record_date,open_today_bal")
    d = requests.get(url, headers=UA, timeout=30).json()["data"][0]
    return float(d["open_today_bal"]) / 1000.0, d["record_date"]

def agenda_eventos(tga_bn):
    """Eventos (estáticos, revisados 13-dic-2026) con impacto en liquidez neta en miles de millones."""
    tga_fecha = "H.4.1"
    try:
        tga_bn, f = tga_dts(); tga_fecha = f"DTS {f[8:10]}-{MESES[int(f[5:7])-1]}"
    except Exception as ex:
        log("dts fail", ex)
    tga = tga_bn if tga_bn else 850.0
    d_tga_dic = round(tga - 850.0, 1)
    return [
        {"fecha": "14-dic → 14-ene", "evento": "Fed: compras de letras (RMP) ~US$10.000M; reinversión ~US$12.400M",
         "delta_bn": 10.0, "texto_delta": "+10.000M", "estado": "Verificado (NY Fed)", "dic": True},
        {"fecha": "15-dic", "evento": "Vencimiento de impuestos de empresas: la TGA sube unos días",
         "delta_bn": None, "texto_delta": "resta, sin monto", "estado": "Estimado"},
        {"fecha": "16-dic", "evento": "Tesoro: recompra de manejo de caja, hasta US$12.500M (1 mes a 2 años)",
         "delta_bn": 12.5, "texto_delta": "hasta +12.500M", "estado": "Tentativo (Tesoro)", "dic": True},
        {"fecha": "17 y 22-dic", "evento": "Tesoro: recompras de soporte de liquidez, hasta US$4.000M y US$6.000M",
         "delta_bn": 0.0, "texto_delta": "≈ 0", "estado": "Tentativo (Tesoro)"},
        {"fecha": "~30-dic", "evento": "Minutas del FOMC de diciembre",
         "delta_bn": None, "texto_delta": "sin efecto directo", "estado": "Fecha estimada"},
        {"fecha": "31-dic", "evento": f"TGA al objetivo del Tesoro: US$850.000M (US${tga*1000:,.0f}M al {tga_fecha}); el repo inverso suele subir en el cierre de año".replace(",", "."),
         "delta_bn": d_tga_dic, "texto_delta": f"{d_tga_dic*1000:+,.0f}M".replace(",", "."),
         "estado": "Supuesto oficial (Tesoro)", "dic": True},
        {"fecha": "26-27-ene", "evento": "FOMC: decisión de tasas y ritmo de RMP",
         "delta_bn": None, "texto_delta": "según decisión", "estado": "Fecha oficial (Fed)"},
        {"fecha": "31-mar", "evento": "TGA al objetivo de US$1 billón",
         "delta_bn": -150.0, "texto_delta": "−150.000M", "estado": "Supuesto oficial (Tesoro)",
         "acumula_dic": True},
    ]
