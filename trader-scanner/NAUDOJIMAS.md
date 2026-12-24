# trader-scanner: naudojimo instrukcija

Visos komandos paleidžiamos iš repozitorijos šaknies:
`python3 trader-scanner/scan.py KOMANDA [parinktys]`. Rezultatai rašomi į `trader/` aplanką.
Duomenys nemokami (Yahoo, Nasdaq Trader, SEC EDGAR, FINRA), gali vėluoti. Tai sąrašai skaitymui,
ne patarimai ir ne orderiai. Tik LONG kryptis.

## 0. Akcijų sąrašas (kartą per savaitę)

| Komanda | Ką daro | Rezultatas |
|---|---|---|
| `universe` | JAV akcijų ir ADR sąrašas iš Nasdaq Trader | `trader/universe.txt` |

## 1. Dienos prekyba (DAILY, PREMARKET, ORB)

| Komanda | Kada | Ką daro | Rezultatas |
|---|---|---|---|
| `daily` | prieš atidarymą | dieniniai setup'ai: 20 d. uždarymo breakout, bull flag, susigrąžintas 20 d. vidurkis, oversold, oversold bounce | `trader/watchlist.json` |
| `premarket` | 4:05-9:30 ET | šiandienos gap'ai: kaina, gap %, aktyvumas, ar laikosi prie maksimumo | `trader/watchlist.json` |
| `orb` | po 9:50 ET | opening range breakout iš 5 min. žvakių | `trader/watchlist.json` |

Dažnos parinktys: `--symbols TSLA,NVDA`, `--watchlist FAILAS`, `--limit 200`, `--at 10:15` (orb),
`--json`, `--no-write` (nerašyti failo).

Toliau: `/trader-news TICKER`, `/trader-entry TICKER`, `/trader-exit`, `/trader-timemachine`,
`/trader-budget`, `/trader-risk`.

## 2. SWING (2-5 prekybos dienos)

| Komanda | Ką daro | Rezultatas |
|---|---|---|
| `swing` | dieniniai swing setup'ai visame sąraše, tada jų premarket būsena (visos būsenos rodomos, invalidated atskirai) | `trader/swing.json` |
| `swing-history` | istorinis patikrinimas: kas pasiekta pirmiau, trigger ar invalidation, per 2/3/5 d. | `trader/swing-history.json` |

Parinktys: `--profile mano.json` (visos ribos konfigūruojamos), `--earnings earnings.json`.

## 3. BOTTOM_REVERSAL (stipriai nukritusios, laikymas iki 5 mėn.)

| Komanda | Ką daro | Rezultatas |
|---|---|---|
| `bottom` | nukritusios akcijos, kurių dugnas nebesileidžia ir atsiranda apsisukimo požymių; mėnesinis, savaitinis, dieninis grafikas, palaikymai ir pasipriešinimai, SEC fundamentai, stadija (kiek pakilo nuo ilgalaikio ir lokalaus dugno), du R:R, pinigų srautas | `trader/bottom.json` |
| `report` | SWING ir BOTTOM TOP 10 kartu | `trader/report.md` |
| `bottom-av` | šiandienos Alpha Vantage fundamentų dalis (dienos limitas, cache) | `trader/cache/...` |
| `bottom-history`, `bottom-stage`, `bottom-research`, `bottom-stability` | istoriniai tyrimai (parametrų variantai, stadijos, R:R, rinkos sąlygos) | `trader/bottom-*.json` |
| `flow-research` | kaupimo / skirstymo rodiklių, FINRA short volume ir Dark Pool tyrimas | `trader/flow-research.json` |

Parinktys: `--drawdown-pct 40`, `--stabilization-weeks 2`, `--valuation trader/valuation.csv`,
`--no-finra`. Pinigų srauto stulpeliai (CMF 60, OBV 20, MFI 14, FINRA short volume) yra tik
informacija apie dugno patikimumą, ne grąžos prognozė.

## 4. INVEST: VALUE, DIVIDEND, GROWTH, QUALITY (2-5 mėnesiai)

| Komanda | Ką daro | Rezultatas |
|---|---|---|
| `invest` | visos likvidžios akcijos ($5, 20 d. vid. apyvarta >= 1 mln.) keturiose kategorijose, kiekviena viena tyrimu pagrįsta tvarka; vaizdas "po kritimo" (>= 30 % žemiau 3 m. maksimumo) su stadija; niekas neatmetama | `trader/invest.json` |
| `invest-research --end 2026-07-01` | istorinis tyrimas, kuriuo pagrįsta tvarka (SEC duomenys pagal paskelbimo datą) | `trader/invest-research.json` |
| `invest-combo` | FCF/P ir S/P deriniai su BOTTOM stadija, CMF 60, OBV, MFI 14 (tik tyrimas) | `trader/invest-combo.json` |

Kaip skaityti `invest` lenteles:

- **S/P** = pajamos / rinkos vertė (didesnis = pigiau). **P/S** = rinkos vertė / pajamos (mažesnis =
  pigiau). Tai tas pats rodiklis, apverstas.
- **DIVIDEND**: pajamingumas (dividendai / kaina) ir padengimas (FCF / dividendai) rodomi atskirai.
  Tvarka pagal padengimą (išmokos tvarumą); lentelė pagal pajamingumą tik palyginimui, nes istoriškai
  didelis pajamingumas nebuvo pranašumas.
- **QUALITY**: stulpelis "Finansinio stabilumo rizika" (neigiama nuosavybė, skola / nuosavybė > 2,
  palūkanų padengimas < 1.5, einamasis likvidumas < 1, neigiamas FCF, nuostolis, grynoji skola > 3x FCF).
  Tai įspėjimai, ne filtras.
- **Duomenų patikra**: pasenusi ataskaita, FCF didesnis už pajamas, FCF > 3x pelno, teigiamas FCF esant
  nuostoliui, pajamos padvigubėjo (įsigijimas ar vienkartinės pajamos), rinkos vertė iš svertinio
  akcijų skaičiaus. Tokias eilutes reikia patikrinti 10-Q / 10-K.
- `n/a` reiškia, kad duomens nėra arba jis nepatikimas (pvz. 20-F emitento rinkos vertė). Akcija lieka
  sąraše.

Parinktys: `--show 20` (kiek eilučių rodyti), `--facts-max-age 7` (po kiek dienų atnaujinti SEC
duomenis), `--plain` (paprastas tekstas vietoj Markdown).

## 5. Konfigūracija

- `trader/config.json`: `sec_user_agent` (įrašykite patys: "Vardas el@paštas"), Alpha Vantage raktas
  (`ALPHA_VANTAGE_KEY` aplinkos kintamasis arba config; niekada nerodomas žurnaluose).
- Visų rezultatų lentelėse tickeris yra Finviz nuoroda, pvz. `[TSLA](https://finviz.com/quote.ashx?t=TSLA)`.

## 6. Ribos

- Tirtos tik šiandien biržoje esančios akcijos (išlikusiųjų šališkumas: realūs nuostoliai buvo didesni).
- Analitikų tikslų ir Forward P/E istorijos nemokamai nėra, jie istoriškai netestuoti.
- Statistika rodo vidurkius tūkstančiuose atvejų, ne konkrečios akcijos ateitį.
