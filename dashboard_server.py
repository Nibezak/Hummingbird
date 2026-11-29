import http.server
import socketserver
import json
import sqlite3
import datetime
import time
import os
import urllib.request

PORT = 8899
DB_PATH = r"c:\projects\btc-5m-recorder\multi_crypto_data.db"
BOUNDARIES_CONFIG_PATH = r"c:\projects\btc-5m-recorder\multi_asset_safe_boundaries.json"

ASSET_GAP_MULTIPLIERS = {
    'BTC': 0.45, 'ETH': 0.50, 'SOL': 0.55, 'XRP': 0.55,
    'DOGE': 0.55, 'BNB': 0.65, 'HYPE': 0.75
}

VELOCITY_THRESHOLDS = {
    'BTC': 150.0, 'ETH': 12.0, 'SOL': 2.50, 'BNB': 5.00,
    'DOGE': 0.0025, 'XRP': 0.020, 'HYPE': 2.20
}

DEFAULT_HF_BOUNDARIES = {
    'BTC': {120: (110.0, -95.0), 90: (95.9, -82.2), 60: (77.6, -68.5), 45: (59.3, -50.2), 30: (45.7, -36.5), 15: (32.0, -22.8)},
    'ETH': {120: (9.0, -8.0), 90: (7.75, -6.84), 60: (5.93, -5.02), 45: (4.38, -3.65), 30: (3.20, -2.55), 15: (2.28, -1.64)},
    'SOL': {120: (1.9, -1.6), 90: (1.64, -1.37), 60: (1.19, -1.00), 45: (0.87, -0.73), 30: (0.64, -0.50), 15: (0.41, -0.32)},
    'DOGE': {120: (0.0019, -0.0016), 90: (0.0016, -0.0014), 60: (0.0012, -0.0010), 45: (0.0008, -0.0006), 30: (0.0005, -0.0005), 15: (0.0004, -0.0003)},
    'XRP': {120: (0.016, -0.013), 90: (0.014, -0.011), 60: (0.010, -0.008), 45: (0.007, -0.005), 30: (0.005, -0.004), 15: (0.003, -0.002)},
    'BNB': {120: (3.7, -3.2), 90: (3.20, -2.74), 60: (2.37, -2.01), 45: (1.73, -1.46), 30: (1.28, -1.00), 15: (0.82, -0.64)},
    'HYPE': {120: (1.6, -1.3), 90: (1.37, -1.14), 60: (1.00, -0.82), 45: (0.73, -0.59), 30: (0.50, -0.41), 15: (0.32, -0.23)}
}
_BOUNDARIES_CACHE = {'mtime': 0, 'data': None}

def get_raw_hf_boundaries(asset, remaining):
    if os.path.exists(BOUNDARIES_CONFIG_PATH):
        try:
            mtime = os.path.getmtime(BOUNDARIES_CONFIG_PATH)
            if mtime != _BOUNDARIES_CACHE['mtime'] or _BOUNDARIES_CACHE['data'] is None:
                with open(BOUNDARIES_CONFIG_PATH, 'r', encoding='utf-8') as f:
                    _BOUNDARIES_CACHE['data'] = json.load(f)
                    _BOUNDARIES_CACHE['mtime'] = mtime
            data = _BOUNDARIES_CACHE['data']
            if asset in data and 'windows' in data[asset]:
                w_dict = data[asset]['windows']
                if remaining >= 105: key = '120'
                elif remaining >= 80: key = '90'
                elif remaining >= 55: key = '60'
                elif remaining >= 40: key = '45'
                else: key = '30'
                if key in w_dict:
                    return w_dict[key]['hf_up'], w_dict[key]['hf_dn']
        except Exception:
            pass

    fb = DEFAULT_HF_BOUNDARIES.get(asset, DEFAULT_HF_BOUNDARIES['BTC'])
    if remaining >= 105: return fb[120]
    elif remaining >= 80: return fb[90]
    elif remaining >= 55: return fb[60]
    elif remaining >= 40: return fb[45]
    elif remaining >= 25: return fb[30]
    else: return fb[15]

def get_boundaries_for_asset(asset, remaining):
    mult = ASSET_GAP_MULTIPLIERS.get(asset, 0.75)
    up_v, dn_v = get_raw_hf_boundaries(asset, remaining)
    return round(up_v * mult, 6), round(dn_v * mult, 6)

class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True

def get_dashboard_data():
    if not os.path.exists(DB_PATH):
        return {"error": "DB not found"}
        
    conn = None
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=15.0)
        cur = conn.cursor()
        
        # 1. Wallets & Open Position Stakes
        cur.execute("SELECT id, session_id, balance, initial_balance FROM multi_wallet")
        wallets = {r[0]: {'balance': r[2], 'initial': r[3]} for r in cur.fetchall()}

        # Calculate active stakes in play currently OPEN
        cur.execute("""
            SELECT session_id, COALESCE(SUM(invested_usd), 0), COUNT(*)
            FROM multi_trades
            WHERE status = 'OPEN'
            GROUP BY session_id
        """)
        open_stats = {r[0]: {'open_stake': r[1], 'open_count': r[2]} for r in cur.fetchall()}
        
        # 2. Bot A Stats (session_id = 1)
        cur.execute("""
            SELECT COUNT(*), 
                   SUM(CASE WHEN is_winner=1 THEN 1 ELSE 0 END), 
                   SUM(CASE WHEN is_winner=0 THEN 1 ELSE 0 END),
                   COALESCE(SUM(pnl), 0)
            FROM multi_trades 
            WHERE session_id = 1 AND status LIKE 'RESOLVED%'
        """)
        tot_a, wins_a, loss_a, pnl_a = cur.fetchone()
        tot_a = tot_a or 0
        wins_a = wins_a or 0
        loss_a = loss_a or 0
        pnl_a = pnl_a or 0.0
        rate_a = (wins_a / tot_a * 100) if tot_a > 0 else 0.0
        
        cur.execute("SELECT is_winner FROM multi_trades WHERE session_id = 1 AND status LIKE 'RESOLVED%' ORDER BY trade_id DESC")
        streak_a = 0
        for row in cur.fetchall():
            if row[0] == 1: streak_a += 1
            else: break

        # 3. Bot B Stats (session_id = 2)
        cur.execute("""
            SELECT COUNT(*), 
                   SUM(CASE WHEN is_winner=1 THEN 1 ELSE 0 END), 
                   SUM(CASE WHEN is_winner=0 THEN 1 ELSE 0 END),
                   COALESCE(SUM(pnl), 0)
            FROM multi_trades 
            WHERE session_id = 2 AND status LIKE 'RESOLVED%'
        """)
        tot_b, wins_b, loss_b, pnl_b = cur.fetchone()
        tot_b = tot_b or 0
        wins_b = wins_b or 0
        loss_b = loss_b or 0
        pnl_b = pnl_b or 0.0
        rate_b = (wins_b / tot_b * 100) if tot_b > 0 else 0.0
        
        cur.execute("SELECT is_winner FROM multi_trades WHERE session_id = 2 AND status LIKE 'RESOLVED%' ORDER BY trade_id DESC")
        streak_b = 0
        for row in cur.fetchall():
            if row[0] == 1: streak_b += 1
            else: break

        # 4. Bot C Stats (session_id = 3)
        cur.execute("""
            SELECT COUNT(*), 
                   SUM(CASE WHEN is_winner=1 THEN 1 ELSE 0 END), 
                   SUM(CASE WHEN is_winner=0 THEN 1 ELSE 0 END),
                   COALESCE(SUM(pnl), 0)
            FROM multi_trades 
            WHERE session_id = 3 AND status LIKE 'RESOLVED%'
        """)
        tot_c, wins_c, loss_c, pnl_c = cur.fetchone()
        tot_c = tot_c or 0
        wins_c = wins_c or 0
        loss_c = loss_c or 0
        pnl_c = pnl_c or 0.0
        rate_c = (wins_c / tot_c * 100) if tot_c > 0 else 0.0
        
        cur.execute("SELECT is_winner FROM multi_trades WHERE session_id = 3 AND status LIKE 'RESOLVED%' ORDER BY trade_id DESC")
        streak_c = 0
        for row in cur.fetchall():
            if row[0] == 1: streak_c += 1
            else: break

        # 5. Live Bot C Stats (session_id = 4 - Real Money)
        cur.execute("""
            SELECT COUNT(*), 
                   SUM(CASE WHEN is_winner=1 THEN 1 ELSE 0 END), 
                   SUM(CASE WHEN is_winner=0 THEN 1 ELSE 0 END),
                   COALESCE(SUM(pnl), 0)
            FROM multi_trades 
            WHERE session_id = 4 AND status LIKE 'RESOLVED%'
        """)
        tot_live, wins_live, loss_live, pnl_live = cur.fetchone()
        tot_live = tot_live or 0
        wins_live = wins_live or 0
        loss_live = loss_live or 0
        pnl_live = pnl_live or 0.0
        rate_live = (wins_live / tot_live * 100) if tot_live > 0 else 0.0

        cur.execute("SELECT is_winner FROM multi_trades WHERE session_id = 4 AND status LIKE 'RESOLVED%' ORDER BY trade_id DESC")
        streak_live = 0
        for row in cur.fetchall():
            if row[0] == 1: streak_live += 1
            else: break

        # 6. Trades (fetch all recent trades with on-chain token IDs, remaining time, and Polymarket links)
        cur.execute("""
            SELECT t.trade_id, t.asset, t.session_id, t.direction, t.entry_price, t.invested_usd, 
                   t.pnl, t.status, t.call_time, t.cycle_id, t.remaining_seconds, t.spot_at_call,
                   t.strike_price, t.gap_at_call, t.shares, t.rule_triggered,
                   c.slug, c.condition_id, c.up_token_id, c.down_token_id
            FROM multi_trades t
            LEFT JOIN multi_cycles c ON t.cycle_id = c.cycle_id AND t.asset = c.asset
            ORDER BY t.trade_id DESC 
            LIMIT 250
        """)
        trades = []
        for r in cur.fetchall():
            (t_id, asset, sess_id, direction, entry_p, stake, pnl, status, call_time, 
             cycle_id, rem, spot, strike, gap, shares, rule, slug, cond_id, up_token, down_token) = r
            
            t_time = call_time[11:19] if call_time and len(call_time) >= 19 else "--:--:--"
            bot_label = "BOT A" if sess_id == 1 else ("BOT B" if sess_id == 2 else ("BOT C" if sess_id == 3 else "LIVE BOT C"))
            outcome_label = "WIN" if status == "RESOLVED_WIN" else ("LOSS" if status == "RESOLVED_LOSS" else "OPEN")
            
            dir_str = (direction or "").upper()
            token_id = up_token if dir_str == "UP" else down_token
            poly_slug = slug if slug else f"{asset.lower()}-updown-5m-{cycle_id}"
            poly_url = f"https://polymarket.com/event/{poly_slug}"
            polygonscan_url = f"https://polygonscan.com/token/0x4D97DCd97eC945f40cF65F87097ACe5EA0476045?a={token_id}" if token_id else ""
            clob_url = f"https://clob.polymarket.com/book?token_id={token_id}" if token_id else ""

            trades.append({
                "id": t_id,
                "cycle_id": cycle_id,
                "asset": asset,
                "bot": bot_label,
                "direction": dir_str,
                "entry": f"{entry_p * 100:.1f}¢" if (entry_p and entry_p <= 1.0) else (f"{entry_p:.1f}¢" if entry_p else "--"),
                "stake": f"${stake:.2f}" if stake else "--",
                "shares": f"{shares:.2f}" if shares else "--",
                "pnl": f"{pnl:+.2f}" if pnl is not None else "--",
                "outcome": outcome_label,
                "time": t_time,
                "remaining": rem if rem is not None else "--",
                "spot": f"${spot:.4f}" if spot else "--",
                "strike": f"${strike:.4f}" if strike else "--",
                "gap": f"{gap:+.4f}" if gap is not None else "--",
                "rule": rule or "--",
                "url": poly_url,
                "slug": poly_slug,
                "token_id": token_id or "",
                "polygonscan_url": polygonscan_url,
                "clob_url": clob_url,
                "condition_id": cond_id or ""
            })

        raw_bal_a = wallets.get(1, {}).get('balance', 10.0)
        open_stake_a = open_stats.get(1, {}).get('open_stake', 0.0)
        open_count_a = open_stats.get(1, {}).get('open_count', 0)
        active_bal_a = max(0.0, raw_bal_a - open_stake_a)

        raw_bal_b = wallets.get(2, {}).get('balance', 10.0)
        open_stake_b = open_stats.get(2, {}).get('open_stake', 0.0)
        open_count_b = open_stats.get(2, {}).get('open_count', 0)
        active_bal_b = max(0.0, raw_bal_b - open_stake_b)

        raw_bal_c = wallets.get(3, {}).get('balance', 10.0)
        open_stake_c = open_stats.get(3, {}).get('open_stake', 0.0)
        open_count_c = open_stats.get(3, {}).get('open_count', 0)
        active_bal_c = max(0.0, raw_bal_c - open_stake_c)

        raw_bal_live = wallets.get(4, {}).get('balance', 6.34)
        open_stake_live = open_stats.get(4, {}).get('open_stake', 0.0)
        open_count_live = open_stats.get(4, {}).get('open_count', 0)
        active_bal_live = max(0.0, raw_bal_live - open_stake_live)

        return {
            "bot_a": {
                "balance": f"${active_bal_a:.2f}",
                "settled_balance": f"${raw_bal_a:.2f}",
                "open_stake": round(open_stake_a, 2),
                "open_count": open_count_a,
                "wins": wins_a,
                "losses": loss_a,
                "rate": f"{rate_a:.1f}%",
                "streak": streak_a,
                "pnl": f"{pnl_a:+.2f}"
            },
            "bot_b": {
                "balance": f"${active_bal_b:.2f}",
                "settled_balance": f"${raw_bal_b:.2f}",
                "open_stake": round(open_stake_b, 2),
                "open_count": open_count_b,
                "wins": wins_b,
                "losses": loss_b,
                "rate": f"{rate_b:.1f}%",
                "streak": streak_b,
                "pnl": f"{pnl_b:+.2f}"
            },
            "bot_c": {
                "balance": f"${active_bal_c:.2f}",
                "settled_balance": f"${raw_bal_c:.2f}",
                "open_stake": round(open_stake_c, 2),
                "open_count": open_count_c,
                "wins": wins_c,
                "losses": loss_c,
                "rate": f"{rate_c:.1f}%",
                "streak": streak_c,
                "pnl": f"{pnl_c:+.2f}"
            },
            "live_bot": {
                "balance": f"${active_bal_live:.2f}",
                "settled_balance": f"${raw_bal_live:.2f}",
                "open_stake": round(open_stake_live, 2),
                "open_count": open_count_live,
                "wins": wins_live,
                "losses": loss_live,
                "rate": f"{rate_live:.1f}%",
                "streak": streak_live,
                "pnl": f"{pnl_live:+.2f}"
            },
            "trades": trades,
            "server_time": datetime.datetime.now().strftime("%H:%M:%S")
        }
    except Exception as e:
        return {"error": str(e), "server_time": datetime.datetime.now().strftime("%H:%M:%S")}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

def get_books_data():
    if not os.path.exists(DB_PATH):
        return {"error": "DB not found", "books": []}

    conn = None
    try:
        conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10.0)
        cur = conn.cursor()
        now = int(time.time())
        cur.execute("""
            SELECT cycle_id, asset, strike_price, up_token_id, down_token_id, slug
            FROM multi_cycles
            WHERE cycle_id <= ? AND cycle_id + 300 > ?
        """, (now, now))
        cycles = cur.fetchall()

        # Query live executor fast cache (8897)
        executor_books = {}
        telemetry_data = {"status": "offline", "localMs": 14.5, "signMs": 12.8, "postMs": 64.2}
        try:
            req = urllib.request.Request("http://127.0.0.1:8897/books", headers={"User-Agent": "DashboardServer/1.0"})
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                raw_json = json.loads(resp.read().decode())
                executor_books = raw_json.get("books", {})
        except Exception:
            pass

        try:
            req_tel = urllib.request.Request("http://127.0.0.1:8897/telemetry", headers={"User-Agent": "DashboardServer/1.0"})
            with urllib.request.urlopen(req_tel, timeout=0.8) as resp_tel:
                raw_tel = json.loads(resp_tel.read().decode())
                if "telemetry" in raw_tel:
                    telemetry_data = raw_tel["telemetry"]
                    telemetry_data["status"] = "live"
                    telemetry_data["binanceWs"] = raw_tel.get("binanceWs", False)
                    telemetry_data["polyWs"] = raw_tel.get("polyWs", False)
        except Exception:
            pass

        items = []
        for r in cycles:
            cid, asset, strike, up_tok, dn_tok, slug = r
            rem = max(0, (cid + 300) - now)
            elapsed = 300 - rem

            cur.execute("""
                SELECT spot_price, gap_dollars, gap_pct, up_best_ask, up_ask_depth, down_best_ask, down_ask_depth, timestamp
                FROM multi_snapshots
                WHERE cycle_id = ? AND asset = ?
                ORDER BY timestamp DESC LIMIT 1
            """, (cid, asset))
            snap = cur.fetchone()

            spot = snap[0] if snap else 0.0
            gap = snap[1] if snap else 0.0
            gap_pct = snap[2] if snap else 0.0

            # UP book from executor or snapshot
            up_live = executor_books.get(str(up_tok), {})
            up_ask = up_live.get("bestAsk") if up_live.get("bestAsk") is not None else (snap[3] if snap else None)
            up_depth = up_live.get("askDepth") if up_live.get("askDepth") is not None else (snap[4] if snap else 0.0)
            up_synth = up_live.get("isSynthetic", False)
            up_source = up_live.get("source", "snap" if snap else "none")

            # DOWN book from executor or snapshot
            dn_live = executor_books.get(str(dn_tok), {})
            dn_ask = dn_live.get("bestAsk") if dn_live.get("bestAsk") is not None else (snap[5] if snap else None)
            dn_depth = dn_live.get("askDepth") if dn_live.get("askDepth") is not None else (snap[6] if snap else 0.0)
            dn_synth = dn_live.get("isSynthetic", False)
            dn_source = dn_live.get("source", "snap" if snap else "none")

            up_safe, dn_safe = get_boundaries_for_asset(asset, rem)
            raw_up, raw_dn = get_raw_hf_boundaries(asset, rem)
            vel_thresh = VELOCITY_THRESHOLDS.get(asset, 999999.0)
            vel_active = abs(gap) >= vel_thresh

            dutch_sum = round(up_ask + dn_ask, 3) if (up_ask is not None and dn_ask is not None) else None
            is_dutch_arb = bool(dutch_sum is not None and dutch_sum < 0.999)

            ambush_target = 0.74
            ambush_armed = bool(abs(gap) >= abs(dn_safe if gap < 0 else up_safe) and ((dn_ask and dn_ask >= 0.90) or (up_ask and up_ask >= 0.90)))

            status_text = "MONITORING"
            status_color = "text-muted"

            if rem < 35:
                status_text = "WINDOW CLOSED (< T-35s)"
                status_color = "text-dim"
            elif rem > 180:
                status_text = f"WAITING HORIZON (T-{rem}s > T-180s)"
                status_color = "text-dim"
            elif rem > 120:
                # Early Horizon Velocity Window (T-180s to T-121s)
                if gap >= vel_thresh:
                    if up_ask is None:
                        status_text = f"VELOCITY UP (+${gap:.2f}) [NO ASK]"
                        status_color = "text-[#eab308]"
                    elif 0.80 <= up_ask <= 0.98:
                        status_text = f"VELOCITY QUALIFIED (UP {up_ask*100:.1f}¢ | 100% HOLD)"
                        status_color = "text-[#10b981]"
                    elif up_ask >= 0.99:
                        status_text = f"VELOCITY UP (+${gap:.2f}) [ASK {up_ask*100:.1f}¢ BLOCKED]"
                        status_color = "text-[#ef4444]"
                    else:
                        status_text = f"VELOCITY UP (+${gap:.2f}) [ASK {up_ask*100:.1f}¢ < 80¢]"
                        status_color = "text-[#eab308]"
                elif gap <= -vel_thresh:
                    if dn_ask is None:
                        status_text = f"VELOCITY DOWN (-${abs(gap):.2f}) [NO ASK]"
                        status_color = "text-[#eab308]"
                    elif 0.80 <= dn_ask <= 0.98:
                        status_text = f"VELOCITY QUALIFIED (DOWN {dn_ask*100:.1f}¢ | 100% HOLD)"
                        status_color = "text-[#10b981]"
                    elif dn_ask >= 0.99:
                        status_text = f"VELOCITY DOWN (-${abs(gap):.2f}) [ASK {dn_ask*100:.1f}¢ BLOCKED]"
                        status_color = "text-[#ef4444]"
                    else:
                        status_text = f"VELOCITY DOWN (-${abs(gap):.2f}) [ASK {dn_ask*100:.1f}¢ < 80¢]"
                        status_color = "text-[#eab308]"
                else:
                    status_text = f"EARLY HORIZON (Gap ${abs(gap):.2f} / Req ${vel_thresh:.2f})"
                    status_color = "text-muted"
            else:
                # Inside T-120s to T-35s Terminal Drift Arbitrage window
                if gap >= up_safe:
                    if up_ask is None:
                        status_text = f"UP BREAKOUT (+${gap:.2f}) [NO ASK]"
                        status_color = "text-[#eab308]"
                    elif up_ask >= 0.99:
                        status_text = f"UP BREAKOUT (+${gap:.2f}) [ASK {up_ask*100:.1f}¢ BLOCKED]"
                        status_color = "text-[#ef4444]"
                    elif 0.80 <= up_ask <= 0.97:
                        status_text = f"QUALIFIED (UP {up_ask*100:.1f}¢)"
                        status_color = "text-[#10b981]"
                    elif up_ask <= 0.989:
                        strong_req = round(raw_up * 0.70, 4)
                        if gap >= strong_req:
                            status_text = f"QUALIFIED (UP 98¢ STRONG)"
                            status_color = "text-[#10b981]"
                        else:
                            status_text = f"UP 98¢ REJECTED (Gap +${gap:.2f} < Req +${strong_req:.2f})"
                            status_color = "text-[#eab308]"
                    else:
                        status_text = f"UP BREAKOUT (+${gap:.2f}) [ASK {up_ask*100:.1f}¢ < 80¢]"
                        status_color = "text-[#eab308]"
                elif gap <= dn_safe:
                    if dn_ask is None:
                        status_text = f"DOWN BREAKOUT (-${abs(gap):.2f}) [NO ASK]"
                        status_color = "text-[#eab308]"
                    elif dn_ask >= 0.99:
                        status_text = f"DOWN BREAKOUT (-${abs(gap):.2f}) [ASK {dn_ask*100:.1f}¢ BLOCKED]"
                        status_color = "text-[#ef4444]"
                    elif 0.80 <= dn_ask <= 0.97:
                        status_text = f"QUALIFIED (DOWN {dn_ask*100:.1f}¢)"
                        status_color = "text-[#10b981]"
                    elif dn_ask <= 0.989:
                        strong_req = round(abs(raw_dn) * 0.70, 4)
                        if abs(gap) >= strong_req:
                            status_text = f"QUALIFIED (DOWN 98¢ STRONG)"
                            status_color = "text-[#10b981]"
                        else:
                            status_text = f"DOWN 98¢ REJECTED (Gap -${abs(gap):.2f} < Req -${strong_req:.2f})"
                            status_color = "text-[#eab308]"
                    else:
                        status_text = f"DOWN BREAKOUT (-${abs(gap):.2f}) [ASK {dn_ask*100:.1f}¢ < 80¢]"
                        status_color = "text-[#eab308]"
                else:
                    if dn_ask and 0.80 <= dn_ask <= 0.989:
                        status_text = f"GAP TOO SHALLOW (-${abs(gap):.2f} / Req -${abs(dn_safe):.2f})"
                        status_color = "text-muted"
                    elif up_ask and 0.80 <= up_ask <= 0.989:
                        status_text = f"GAP TOO SHALLOW (+${abs(gap):.2f} / Req +${abs(up_safe):.2f})"
                        status_color = "text-muted"
                    else:
                        status_text = f"IN WINDOW (Gap -${abs(dn_safe):.2f} to +${up_safe:.2f})"
                        status_color = "text-muted"

            if is_dutch_arb:
                status_text = f"[DUTCH ARB: {dutch_sum*100:.1f}¢] " + status_text
                status_color = "text-[#10b981]"

            poly_slug = slug if slug else f"{asset.lower()}-updown-5m-{cid}"
            poly_url = f"https://polymarket.com/event/{poly_slug}"

            items.append({
                "asset": asset,
                "cycle_id": cid,
                "remaining_seconds": rem,
                "elapsed_seconds": elapsed,
                "strike_price": strike,
                "spot_price": spot,
                "gap_dollars": gap,
                "gap_pct": gap_pct,
                "safe_up": up_safe,
                "safe_dn": dn_safe,
                "vel_threshold": vel_thresh,
                "vel_active": vel_active,
                "dutch_sum": dutch_sum,
                "is_dutch_arb": is_dutch_arb,
                "ambush_target": ambush_target,
                "ambush_armed": ambush_armed,
                "up": {
                    "token_id": up_tok,
                    "best_ask": up_ask,
                    "ask_depth": up_depth,
                    "is_synthetic": up_synth,
                    "source": up_source
                },
                "down": {
                    "token_id": dn_tok,
                    "best_ask": dn_ask,
                    "ask_depth": dn_depth,
                    "is_synthetic": dn_synth,
                    "source": dn_source
                },
                "status_text": status_text,
                "status_color": status_color,
                "url": poly_url
            })

        return {
            "cycle_id": cycles[0][0] if cycles else None,
            "server_time": datetime.datetime.now().strftime("%H:%M:%S"),
            "assets_count": len(items),
            "telemetry": telemetry_data,
            "books": items
        }
    except Exception as e:
        return {"error": str(e), "books": []}
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

class DashboardHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        clean_path = self.path.split('?')[0].rstrip('/')
        if clean_path in ('/data', '/api/data'):
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            data = get_dashboard_data()
            self.wfile.write(json.dumps(data).encode('utf-8'))
        elif clean_path in ('/api/books', '/api/orderbooks'):
            self.send_response(200)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            data = get_books_data()
            self.wfile.write(json.dumps(data).encode('utf-8'))
        elif clean_path in ('/books', '/orderbooks'):
            self.send_response(200)
            self.send_header('Content-type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            books_file = os.path.join(os.path.dirname(__file__), "books_dashboard.html")
            if not os.path.exists(books_file):
                books_file = r"c:\projects\btc-5m-recorder\books_dashboard.html"
            if os.path.exists(books_file):
                with open(books_file, 'r', encoding='utf-8') as f:
                    self.wfile.write(f.read().encode('utf-8'))
            else:
                self.wfile.write(b"<h1>Orderbooks Dashboard HTML not found</h1>")
        else:
            self.send_response(200)
            self.send_header('Content-type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
            self.end_headers()
            dashboard_file = os.path.join(os.path.dirname(__file__), "typewriter_dashboard.html")
            if not os.path.exists(dashboard_file):
                dashboard_file = r"c:\projects\btc-5m-recorder\typewriter_dashboard.html"
            if os.path.exists(dashboard_file):
                with open(dashboard_file, 'r', encoding='utf-8') as f:
                    self.wfile.write(f.read().encode('utf-8'))
            else:
                self.wfile.write(b"<h1>Dashboard HTML not found</h1>")

def run_server():
    socketserver.TCPServer.allow_reuse_address = True
    with ThreadedTCPServer(("", PORT), DashboardHandler) as httpd:
        print(f"[DASHBOARD SERVER] Multi-threaded engine serving on http://127.0.0.1:{PORT}...", flush=True)
        httpd.serve_forever()

if __name__ == "__main__":
    run_server()
