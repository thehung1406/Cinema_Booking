import { useEffect, useRef, useState } from "react";
import api from "../../config/api";
import { errorText } from "./adminData";
import { CinemaOperationRetry, CinemaRecoveryHint } from "./AdminShared";

export default function CinemaOperations({ permissions }) {
  const [items, setItems] = useState([]);
  const [error, setError] = useState("");
  const known = useRef(new Map());
  const allowed = permissions.some((p) => ["rooms.manage", "showtimes.manage", "seat_types.manage"].includes(p));
  useEffect(() => {
    if (!allowed) return;
    let active = true;
    let running = false;
    const controller = new AbortController();
    const load = async () => {
      if (running) return;
      running = true;
      try {
        const { data } = await api.get("/admin/cinema-operations", { signal: controller.signal });
        if (!active) return;
        for (const item of data.items) {
          if (known.current.has(item.operation_id) && known.current.get(item.operation_id) !== item.status && ["DONE", "FAILED"].includes(item.status)) {
            window.dispatchEvent(new Event("cinema-operation-updated"));
          }
          known.current.set(item.operation_id, item.status);
        }
        const parked = data.items.filter((item) => item.status === "NEEDS_ATTENTION");
        const recent = data.items.filter((item) => !["DONE", "NEEDS_ATTENTION"].includes(item.status)).slice(0, 10);
        setItems([...parked, ...recent]);
        setError("");
      } catch (err) {
        if (active && err.code !== "ERR_CANCELED") setError(errorText(err));
      } finally { running = false; }
    };
    load();
    const timer = setInterval(load, 3000);
    window.addEventListener("cinema-operation-submitted", load);
    return () => {
      active = false; controller.abort(); clearInterval(timer);
      window.removeEventListener("cinema-operation-submitted", load);
    };
  }, [allowed]);
  if (!allowed || (!items.length && !error)) return null;
  return <details className="admin-panel admin-operations" open={Boolean(error) || items.some(item => ["FAILED", "NEEDS_ATTENTION"].includes(item.status))} aria-label="Tác vụ cấu hình rạp">
    <summary>Tác vụ cấu hình rạp <span className="admin-badge">{items.length} tác vụ</span></summary>
    {error && <p role="alert" className="admin-error">{error}</p>}
    {items.map((item) => <div key={item.operation_id}>
      <p role="status" className={["FAILED", "NEEDS_ATTENTION"].includes(item.status) ? "admin-error" : "admin-notice"}>
        Phòng #{item.room_id} · {item.status}: {item.message}
        {item.status === "FAILED" && " Kiểm tra lại cấu hình và trạng thái bán trước khi gửi tác vụ mới."}
        {item.status === "NEEDS_ATTENTION" && <> <CinemaRecoveryHint operation={item} /></>}
      </p>
      <CinemaOperationRetry operation={item} onResumed={(resumed) => {
        setItems((current) => current.map((row) => row.operation_id === resumed.operation_id ? resumed : row));
      }} />
    </div>)}
  </details>;
}
