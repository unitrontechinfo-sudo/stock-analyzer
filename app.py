# -*- coding: utf-8 -*-
from flask import Flask, render_template, request, Response, stream_with_context
import finnhub
import anthropic
from datetime import datetime, timedelta
import json
import sqlite3
import os

from dotenv import load_dotenv
load_dotenv()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
FINNHUB_API_KEY = os.environ.get("FINNHUB_API_KEY", "")

finnhub_client = finnhub.Client(api_key=FINNHUB_API_KEY)
anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

app = Flask(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "")
DB_PATH = os.path.join(os.path.dirname(__file__), 'history.db')


def _get_conn():
    if DATABASE_URL:
        import psycopg2
        return psycopg2.connect(DATABASE_URL), True
    return sqlite3.connect(DB_PATH), False


def init_db():
    conn, is_pg = _get_conn()
    try:
        cur = conn.cursor()
        if is_pg:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS search_history (
                    id SERIAL PRIMARY KEY,
                    ticker TEXT NOT NULL,
                    company_name TEXT,
                    searched_at TEXT NOT NULL,
                    report_text TEXT
                )
            ''')
            cur.execute('ALTER TABLE search_history ADD COLUMN IF NOT EXISTS report_text TEXT')
        else:
            cur.execute('''
                CREATE TABLE IF NOT EXISTS search_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    company_name TEXT,
                    searched_at TEXT NOT NULL,
                    report_text TEXT
                )
            ''')
            try:
                cur.execute('ALTER TABLE search_history ADD COLUMN report_text TEXT')
            except Exception:
                pass
        conn.commit()
    finally:
        conn.close()


def save_search(ticker, company_name=None, report_text=None):
    conn, is_pg = _get_conn()
    ph = '%s' if is_pg else '?'
    try:
        cur = conn.cursor()
        cur.execute(
            f'INSERT INTO search_history (ticker, company_name, searched_at, report_text) VALUES ({ph}, {ph}, {ph}, {ph})',
            (ticker, company_name, datetime.now().strftime('%Y-%m-%d %H:%M:%S'), report_text)
        )
        conn.commit()
    finally:
        conn.close()


def get_recent_searches(limit=10):
    conn, is_pg = _get_conn()
    ph = '%s' if is_pg else '?'
    try:
        cur = conn.cursor()
        cur.execute(f'''
            SELECT ticker, company_name, MAX(searched_at) as searched_at,
                   MAX(CASE WHEN report_text IS NOT NULL THEN 1 ELSE 0 END) as has_report
            FROM search_history
            GROUP BY ticker, company_name
            ORDER BY MAX(searched_at) DESC
            LIMIT {ph}
        ''', (limit,))
        rows = cur.fetchall()
        return [{'ticker': r[0], 'company_name': r[1], 'searched_at': r[2], 'has_report': bool(r[3])} for r in rows]
    finally:
        conn.close()


def get_saved_report(ticker):
    conn, is_pg = _get_conn()
    ph = '%s' if is_pg else '?'
    try:
        cur = conn.cursor()
        cur.execute(f'''
            SELECT report_text FROM search_history
            WHERE ticker = {ph} AND report_text IS NOT NULL
            ORDER BY searched_at DESC
            LIMIT 1
        ''', (ticker,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        conn.close()


init_db()


def get_company_profile(ticker):
    try:
        return finnhub_client.company_profile2(symbol=ticker)
    except Exception:
        return {}


def get_quote(ticker):
    try:
        return finnhub_client.quote(ticker)
    except Exception:
        return {}


def get_basic_financials(ticker):
    try:
        data = finnhub_client.company_basic_financials(ticker, 'all')
        m = data.get('metric', {})
        return {
            "52주 최고": m.get("52WeekHigh"),
            "52주 최저": m.get("52WeekLow"),
            "52주 수익률(%)": m.get("52WeekTotalReturn"),
            "PER (TTM)": m.get("peBasicExclExtraTTM"),
            "PBR": m.get("pbAnnual"),
            "EPS (TTM)": m.get("epsBasicExclExtraAnnual"),
            "ROE (%)": m.get("roeAnnual"),
            "ROA (%)": m.get("roaAnnual"),
            "부채비율": m.get("totalDebt/totalEquityAnnual"),
            "영업이익률 (%)": m.get("operatingMarginAnnual"),
            "순이익률 (%)": m.get("netProfitMarginAnnual"),
            "배당수익률 (%)": m.get("dividendYieldIndicatedAnnual"),
            "시가총액(M)": m.get("marketCapitalization"),
            "베타": m.get("beta"),
        }
    except Exception:
        return {}


def get_earnings(ticker):
    try:
        earnings = finnhub_client.company_earnings(ticker, limit=4)
        return [
            {
                "기간": e.get("period"),
                "실제 EPS": e.get("actual"),
                "예상 EPS": e.get("estimate"),
                "서프라이즈": e.get("surprise"),
                "서프라이즈(%)": e.get("surprisePercent"),
            }
            for e in earnings
        ]
    except Exception:
        return []


def get_recommendation(ticker):
    try:
        trends = finnhub_client.recommendation_trends(ticker)
        return [
            {
                "기간": t.get("period"),
                "강력매수": t.get("strongBuy"),
                "매수": t.get("buy"),
                "중립": t.get("hold"),
                "매도": t.get("sell"),
                "강력매도": t.get("strongSell"),
            }
            for t in trends[:3]
        ]
    except Exception:
        return []


def get_price_target(ticker):
    try:
        pt = finnhub_client.price_target(ticker)
        return {
            "목표주가 평균": pt.get("targetMean"),
            "목표주가 최고": pt.get("targetHigh"),
            "목표주가 최저": pt.get("targetLow"),
            "애널리스트 수": pt.get("numberOfAnalysts"),
        }
    except Exception:
        return {}


def get_news(ticker):
    today = datetime.now().strftime("%Y-%m-%d")
    month_ago = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    try:
        news = finnhub_client.company_news(ticker, _from=month_ago, to=today)
        return [
            {
                "제목": item.get("headline", ""),
                "요약": item.get("summary", "")[:200],
                "출처": item.get("source", ""),
                "날짜": datetime.fromtimestamp(item.get("datetime", 0)).strftime("%Y-%m-%d"),
                "url": item.get("url", ""),
            }
            for item in news[:10]
        ]
    except Exception:
        return []


def translate_headlines(news_list):
    if not news_list:
        return news_list
    headlines = [n["제목"] for n in news_list]
    numbered = "\n".join(f"{i+1}. {h}" for i, h in enumerate(headlines))
    try:
        msg = anthropic_client.messages.create(
            model="claude-haiku-4-5-20251001",
            max_tokens=1000,
            messages=[{
                "role": "user",
                "content": f"아래 영어 뉴스 헤드라인을 자연스러운 한국어로 번역해주세요. 번호와 번역문만 출력하고 다른 설명은 하지 마세요.\n\n{numbered}"
            }]
        )
        lines = msg.content[0].text.strip().split("\n")
        for i, line in enumerate(lines):
            if i < len(news_list):
                translated = line.split(". ", 1)[-1].strip() if ". " in line else line.strip()
                if translated:
                    news_list[i]["제목_ko"] = translated
    except Exception:
        pass
    return news_list


def get_sentiment(ticker):
    try:
        s = finnhub_client.news_sentiment(ticker)
        return {
            "주간 기사 수": s.get("buzz", {}).get("articlesInLastWeek"),
            "뉴스 점수": s.get("companyNewsScore"),
            "강세 비율(%)": s.get("sentiment", {}).get("bullishPercent"),
            "약세 비율(%)": s.get("sentiment", {}).get("bearishPercent"),
        }
    except Exception:
        return {}


def build_prompt(ticker, profile, quote, financials, earnings, recommendation, price_target, news, sentiment):
    current = quote.get("c")
    prev_close = quote.get("pc")
    change_pct = round((current - prev_close) / prev_close * 100, 2) if current and prev_close else None

    return f"""당신은 미국 주식 전문 애널리스트입니다. 아래 데이터를 바탕으로 {ticker} 종목에 대한 종합 분석 리포트를 한국어로 작성해주세요.

다음 항목을 포함해 명확하고 읽기 쉽게 작성해주세요:
1. 종목 현황 요약 (주가, 시가총액, 밸류에이션)
2. 최근 주가 동향
3. 실적 분석 (어닝 서프라이즈 포함)
4. 애널리스트 의견 및 목표주가
5. 최근 주요 뉴스 및 이슈
6. 투자 포인트 및 리스크 요인
7. 종합 의견

## 기업 프로필
- 종목명: {profile.get('name', ticker)} ({ticker})
- 거래소: {profile.get('exchange')} | 산업: {profile.get('finnhubIndustry')}

## 현재 주가
- 현재가: ${current} | 전일 대비: {change_pct}%
- 당일 범위: ${quote.get('l')} ~ ${quote.get('h')} | 시가: ${quote.get('o')}

## 주요 재무 지표
{json.dumps(financials, ensure_ascii=False, indent=2)}

## 최근 4분기 실적
{json.dumps(earnings, ensure_ascii=False, indent=2)}

## 애널리스트 투자의견
{json.dumps(recommendation, ensure_ascii=False, indent=2)}

## 목표주가
{json.dumps(price_target, ensure_ascii=False, indent=2)}

## 뉴스 감성
{json.dumps(sentiment, ensure_ascii=False, indent=2)}

## 최근 30일 뉴스
{json.dumps(news, ensure_ascii=False, indent=2)}"""


def get_candles(ticker, period='3mo', interval='1d'):
    try:
        import requests as req
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'application/json',
        }
        url = f'https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval={interval}&range={period}'
        r = req.get(url, headers=headers, timeout=10)
        r.raise_for_status()
        result = r.json().get('chart', {}).get('result', [])
        if not result:
            return []
        result = result[0]
        timestamps = result.get('timestamp', [])
        q = result.get('indicators', {}).get('quote', [{}])[0]
        opens  = q.get('open',   [])
        highs  = q.get('high',   [])
        lows   = q.get('low',    [])
        closes = q.get('close',  [])
        vols   = q.get('volume', [])
        candles = []
        for t, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, vols):
            if None in (o, h, l, c):
                continue
            candles.append({
                'time':   t,
                'open':   round(o, 4),
                'high':   round(h, 4),
                'low':    round(l, 4),
                'close':  round(c, 4),
                'volume': int(v) if v else 0,
            })
        return candles
    except Exception:
        return []


@app.route("/candles")
def candles_api():
    ticker = request.args.get("ticker", "").upper().strip()
    range_ = request.args.get("range", "3mo")
    if not ticker:
        return Response("[]", mimetype='application/json')
    interval_map = {
        '1d': '5m', '5d': '60m', '1mo': '1d',
        '3mo': '1d', 'ytd': '1d', '1y': '1d', '5y': '1wk',
    }
    interval = interval_map.get(range_, '1d')
    data = get_candles(ticker, range_, interval)
    return Response(json.dumps(data), mimetype='application/json')


@app.route("/recent")
def recent():
    return Response(json.dumps(get_recent_searches(), ensure_ascii=False), mimetype='application/json')


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/report/<ticker>")
def get_report(ticker):
    ticker = ticker.upper().strip()
    report = get_saved_report(ticker)
    conn, is_pg = _get_conn()
    ph = '%s' if is_pg else '?'
    try:
        cur = conn.cursor()
        cur.execute(
            f'SELECT company_name FROM search_history WHERE ticker = {ph} ORDER BY searched_at DESC LIMIT 1',
            (ticker,)
        )
        row = cur.fetchone()
        company_name = row[0] if row else ticker
    finally:
        conn.close()
    return Response(json.dumps({
        'ticker': ticker,
        'company_name': company_name,
        'report_text': report,
    }, ensure_ascii=False), mimetype='application/json')


@app.route("/analyze")
def analyze():
    ticker = request.args.get("ticker", "").upper().strip()
    if not ticker:
        return Response("티커를 입력해주세요.", status=400)

    def generate():
        try:
            yield f"data: {json.dumps({'type': 'status', 'msg': '기업 프로필 수집 중...'})}\n\n"
            profile = get_company_profile(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '현재 주가 수집 중...'})}\n\n"
            quote = get_quote(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '재무 지표 수집 중...'})}\n\n"
            financials = get_basic_financials(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '실적 데이터 수집 중...'})}\n\n"
            earnings = get_earnings(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '애널리스트 의견 수집 중...'})}\n\n"
            recommendation = get_recommendation(ticker)
            price_target = get_price_target(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '뉴스 및 감성 분석 수집 중...'})}\n\n"
            news = get_news(ticker)
            sentiment = get_sentiment(ticker)

            yield f"data: {json.dumps({'type': 'status', 'msg': '뉴스 헤드라인 번역 중...'})}\n\n"
            news = translate_headlines(news)

            yield f"data: {json.dumps({'type': 'status', 'msg': '3개월 주가 차트 데이터 수집 중...'})}\n\n"
            candles = get_candles(ticker, '3mo', '1d')

            current = quote.get("c")
            prev_close = quote.get("pc")
            change_pct = round((current - prev_close) / prev_close * 100, 2) if current and prev_close else None

            meta = {
                "name": profile.get("name", ticker),
                "logo": profile.get("logo", ""),
                "exchange": profile.get("exchange", ""),
                "industry": profile.get("finnhubIndustry", ""),
                "price": current,
                "change_pct": change_pct,
                "high": quote.get("h"),
                "low": quote.get("l"),
                "week52_high": financials.get("52주 최고"),
                "week52_low": financials.get("52주 최저"),
                "per": financials.get("PER (TTM)"),
                "beta": financials.get("베타"),
                "target_mean": price_target.get("목표주가 평균"),
                "news": news,
                "candles": candles,
            }
            yield f"data: {json.dumps({'type': 'meta', 'data': meta})}\n\n"

            yield f"data: {json.dumps({'type': 'status', 'msg': 'Claude AI 분석 중...'})}\n\n"

            full_report = []
            prompt = build_prompt(ticker, profile, quote, financials, earnings, recommendation, price_target, news, sentiment)
            with anthropic_client.messages.stream(
                model="claude-sonnet-4-6",
                max_tokens=8000,
                messages=[{"role": "user", "content": prompt}],
            ) as stream:
                for text in stream.text_stream:
                    full_report.append(text)
                    yield f"data: {json.dumps({'type': 'chunk', 'text': text})}\n\n"

            save_search(ticker, profile.get('name'), ''.join(full_report))
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'msg': str(e)})}\n\n"

    resp = Response(stream_with_context(generate()), mimetype="text/event-stream")
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['X-Accel-Buffering'] = 'no'
    return resp


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
