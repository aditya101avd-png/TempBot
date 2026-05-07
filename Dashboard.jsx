import { useState, useEffect, useRef } from "react";

const WS_URL = `ws://${window.location.host}/ws`;

const REGIME_COLOR = {
  trending_up: "#22c55e",
  trending_down: "#ef4444",
  choppy: "#f59e0b",
  mean_reverting: "#3b82f6",
  volatility_expansion: "#a855f7",
  panic: "#dc2626",
  short_squeeze: "#10b981",
  unknown: "#6b7280",
};

function Badge({ label, color }) {
  return (
    <span style={{
      background: color + "22", color, border: `1px solid ${color}44`,
      borderRadius: 6, padding: "2px 10px", fontSize: 12, fontWeight: 600,
    }}>{label}</span>
  );
}

function StatBox({ label, value, sub, color }) {
  return (
    <div style={{
      background: "rgba(255,255,255,0.03)", border: "1px solid rgba(255,255,255,0.08)",
      borderRadius: 10, padding: "14px 18px", minWidth: 130,
    }}>
      <div style={{ color: "#6b7280", fontSize: 11, marginBottom: 4, textTransform: "uppercase", letterSpacing: 1 }}>{label}</div>
      <div style={{ color: color || "#f1f5f9", fontSize: 22, fontWeight: 700, fontFamily: "monospace" }}>{value}</div>
      {sub && <div style={{ color: "#4b5563", fontSize: 11, marginTop: 2 }}>{sub}</div>}
    </div>
  );
}

function SignalCard({ signal }) {
  const dir_color = signal.direction === "long" ? "#22c55e" : "#ef4444";
  return (
    <div style={{
      border: `1px solid ${signal.validated ? dir_color + "44" : "#374151"}`,
      borderLeft: `3px solid ${signal.validated ? dir_color : "#6b7280"}`,
      borderRadius: 8, padding: "10px 14px", marginBottom: 8,
      background: "rgba(255,255,255,0.02)", fontSize: 13,
    }}>
      <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 6 }}>
        <Badge label={signal.direction?.toUpperCase()} color={dir_color} />
        <Badge label={signal.validated ? "AI APPROVED" : "AI REJECTED"} color={signal.validated ? "#22c55e" : "#ef4444"} />
        <span style={{ color: "#9ca3af", fontSize: 12, marginLeft: "auto" }}>Score: {signal.score?.toFixed(0)}</span>
      </div>
      <div style={{ color: "#9ca3af", fontSize: 12, marginBottom: 4 }}>
        Entry {signal.entry?.[0]?.toFixed(2)}–{signal.entry?.[1]?.toFixed(2)} · SL {signal.sl?.toFixed(2)} · TGT {signal.target?.toFixed(2)} · R:R {signal.rr?.toFixed(2)}
      </div>
      <div style={{ color: "#6b7280", fontSize: 11 }}>{signal.reasoning}</div>
    </div>
  );
}

function OrderCard({ order }) {
  const color = order.direction === "long" ? "#22c55e" : "#ef4444";
  return (
    <div style={{
      border: `1px solid ${color}33`, borderLeft: `3px solid ${color}`,
      borderRadius: 8, padding: "10px 14px", marginBottom: 8,
      background: "rgba(255,255,255,0.02)", fontSize: 13,
    }}>
      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <Badge label={order.direction?.toUpperCase()} color={color} />
        {order.paper && <Badge label="PAPER" color="#f59e0b" />}
        <span style={{ color: "#9ca3af", fontSize: 12 }}>Qty: {order.qty} @ {order.fill?.toFixed(2)}</span>
        <span style={{ color: "#9ca3af", fontSize: 12, marginLeft: "auto" }}>
          SL {order.sl?.toFixed(2)} · TGT {order.target?.toFixed(2)}
        </span>
      </div>
    </div>
  );
}

export default function Dashboard() {
  const [state, setState] = useState({
    status: "connecting", narration: "", regime: "unknown",
    open_trades: 0, daily_pnl: 0, ltp_map: {},
  });
  const [signals, setSignals] = useState([]);
  const [orders, setOrders] = useState([]);
  const [narrations, setNarrations] = useState([]);
  const [ticks, setTicks] = useState({});
  const [connected, setConnected] = useState(false);
  const wsRef = useRef(null);
  const reconnRef = useRef(null);

  useEffect(() => {
    connect();
    return () => { wsRef.current?.close(); clearTimeout(reconnRef.current); };
  }, []);

  function connect() {
    try {
      const ws = new WebSocket(WS_URL);
      wsRef.current = ws;

      ws.onopen = () => setConnected(true);
      ws.onclose = () => {
        setConnected(false);
        reconnRef.current = setTimeout(connect, 3000);
      };
      ws.onerror = () => ws.close();

      ws.onmessage = (e) => {
        const msg = JSON.parse(e.data);
        if (msg.type === "state") setState(s => ({ ...s, ...msg.data }));
        else if (msg.type === "narration") {
          setState(s => ({ ...s, narration: msg.data.text, regime: msg.data.regime }));
          setNarrations(n => [msg.data, ...n].slice(0, 20));
        }
        else if (msg.type === "signal") setSignals(s => [msg.data, ...s].slice(0, 30));
        else if (msg.type === "order") setOrders(o => [msg.data, ...o].slice(0, 50));
        else if (msg.type === "tick") setTicks(t => ({ ...t, [msg.data.instrument]: msg.data }));
      };
    } catch (e) {
      reconnRef.current = setTimeout(connect, 3000);
    }
  }

  const pnl = state.daily_pnl || 0;
  const regime = state.regime || "unknown";
  const regColor = REGIME_COLOR[regime] || "#6b7280";

  return (
    <div style={{
      minHeight: "100vh", background: "#0a0a0f", color: "#f1f5f9",
      fontFamily: "'JetBrains Mono', 'Fira Code', monospace",
      padding: "20px 24px",
    }}>
      {/* Header */}
      <div style={{ display: "flex", alignItems: "center", gap: 16, marginBottom: 20 }}>
        <div style={{ fontSize: 18, fontWeight: 700, letterSpacing: 2, color: "#f1f5f9" }}>
          ◈ AI TRADING TERMINAL
        </div>
        <Badge label={connected ? "LIVE" : "DISCONNECTED"} color={connected ? "#22c55e" : "#ef4444"} />
        <Badge label={`REGIME: ${regime.toUpperCase().replace("_", " ")}`} color={regColor} />
        <div style={{ marginLeft: "auto", color: "#4b5563", fontSize: 12 }}>
          {new Date().toLocaleTimeString()}
        </div>
      </div>

      {/* Stats row */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 12, marginBottom: 20 }}>
        <StatBox label="Daily PnL" value={`₹${pnl >= 0 ? "+" : ""}${pnl.toFixed(0)}`} color={pnl >= 0 ? "#22c55e" : "#ef4444"} />
        <StatBox label="Open Trades" value={state.open_trades} color="#f1f5f9" />
        <StatBox label="Equity" value={`₹${state.current_equity?.toFixed(0) || 0}`} color="#f1f5f9" />
        <StatBox label="Daily DD" value={`${state.daily_drawdown_pct?.toFixed(2) || 0}%`} color={state.daily_drawdown_pct <= 0 ? "#22c55e" : "#ef4444"} />
        <StatBox label="Weekly DD" value={`${state.weekly_drawdown_pct?.toFixed(2) || 0}%`} color={state.weekly_drawdown_pct <= 0 ? "#22c55e" : "#ef4444"} />
        <StatBox label="Open Exposure" value={`${state.total_open_exposure_pct?.toFixed(2) || 0}%`} color="#f59e0b" />
        <StatBox label="Spread" value={`${state.live_spread_pct?.toFixed(2) || 0}%`} color="#f59e0b" />
        <StatBox label="Slippage" value={`${state.live_slippage_pct?.toFixed(2) || 0}%`} color="#f59e0b" />
        <StatBox label="Regime Mult" value={`${(state.regime_multiplier || 1.0).toFixed(2)}x`} color="#3b82f6" />
        <StatBox label="AI Conf Mult" value={`${(state.ai_confidence_multiplier || 1.0).toFixed(2)}x`} color="#a855f7" />
        <StatBox label="Cooldown" value={state.cooldown_status ? "ON" : "OFF"} color={state.cooldown_status ? "#f59e0b" : "#22c55e"} />
        <StatBox label="Kill Switch" value={state.kill_switch_status ? "ACTIVE" : "CLEAR"} color={state.kill_switch_status ? "#dc2626" : "#22c55e"} />
        {Object.entries(ticks).slice(0, 2).map(([token, t]) => (
          <StatBox key={token} label={`${token}`}
            value={t.ltp?.toFixed(2)}
            sub={`VWAP ${t.vwap?.toFixed(2)} · DI ${t.depth_imbalance?.toFixed(2)}`}
          />
        ))}
      </div>

      {/* Narration box */}
      <div style={{
        background: "rgba(168,85,247,0.06)", border: "1px solid rgba(168,85,247,0.2)",
        borderRadius: 10, padding: "14px 18px", marginBottom: 20,
      }}>
        <div style={{ color: "#a855f7", fontSize: 11, fontWeight: 600, marginBottom: 8, letterSpacing: 1 }}>
          ◈ AI MARKET NARRATION
        </div>
        <div style={{ color: "#d1d5db", fontSize: 14, lineHeight: 1.6 }}>
          {state.narration || "Waiting for market data..."}
        </div>
      </div>

      {/* Main content grid */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>

        {/* Signals column */}
        <div>
          <div style={{ color: "#6b7280", fontSize: 11, fontWeight: 600, letterSpacing: 1, marginBottom: 10 }}>
            ◈ TRADE SIGNALS
          </div>
          {signals.length === 0 && (
            <div style={{ color: "#374151", fontSize: 13, padding: "20px 0" }}>No signals yet...</div>
          )}
          {signals.slice(0, 10).map((s, i) => <SignalCard key={i} signal={s} />)}
        </div>

        {/* Orders + narration history */}
        <div>
          <div style={{ color: "#6b7280", fontSize: 11, fontWeight: 600, letterSpacing: 1, marginBottom: 10 }}>
            ◈ ORDERS
          </div>
          {orders.length === 0 && (
            <div style={{ color: "#374151", fontSize: 13, padding: "20px 0" }}>No orders yet...</div>
          )}
          {orders.slice(0, 5).map((o, i) => <OrderCard key={i} order={o} />)}

          <div style={{ color: "#6b7280", fontSize: 11, fontWeight: 600, letterSpacing: 1, margin: "20px 0 10px" }}>
            ◈ NARRATION HISTORY
          </div>
          {narrations.slice(0, 5).map((n, i) => (
            <div key={i} style={{
              borderLeft: `2px solid ${REGIME_COLOR[n.regime] || "#374151"}`,
              paddingLeft: 12, marginBottom: 10, fontSize: 12, color: "#9ca3af", lineHeight: 1.5,
            }}>
              <span style={{ color: REGIME_COLOR[n.regime] || "#6b7280", fontSize: 10 }}>
                {n.regime?.toUpperCase()} ·{" "}
              </span>
              {n.text}
            </div>
          ))}
        </div>
      </div>

      {/* Control bar */}
      <div style={{
        marginTop: 20, display: "flex", gap: 10,
        borderTop: "1px solid rgba(255,255,255,0.05)", paddingTop: 16,
      }}>
        {["pause", "resume", "force_exit_all"].map(action => (
          <button key={action}
            onClick={() => fetch(`http://localhost:8000/control/${action}`, { method: "POST" })}
            style={{
              background: "rgba(255,255,255,0.05)", border: "1px solid rgba(255,255,255,0.1)",
              color: "#9ca3af", borderRadius: 6, padding: "6px 14px", cursor: "pointer",
              fontSize: 12, letterSpacing: 1,
            }}>
            {action.toUpperCase().replace("_", " ")}
          </button>
        ))}
        <div style={{ marginLeft: "auto", color: "#374151", fontSize: 11 }}>
          Paper mode: {JSON.stringify(state.paper)} · All trades simulated
        </div>
      </div>
    </div>
  );
}
