import { useState } from "react";

import { updateTelemetryHealthPolicy } from "./api";
import type { Equipment, TelemetryHealth } from "./types";

export default function TelemetryHealthDialog({ equipment, health, onClose, onSaved }: {
  equipment: Equipment;
  health: TelemetryHealth;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [enabled, setEnabled] = useState(health.stale_after_seconds !== null);
  const [seconds, setSeconds] = useState(String(health.stale_after_seconds ?? 60));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await updateTelemetryHealthPolicy(equipment.id, {
        enabled,
        stale_after_seconds: enabled ? Number(seconds) : null,
      });
      onSaved();
      onClose();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Не удалось сохранить настройку");
    } finally {
      setSaving(false);
    }
  };

  return <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="modal" role="dialog" aria-modal="true" aria-labelledby="telemetry-health-title">
      <header><div><p className="eyebrow">Контроль связи</p><h2 id="telemetry-health-title">{equipment.code} · телеметрия</h2></div><button className="icon-button" type="button" onClick={onClose} aria-label="Закрыть настройку">×</button></header>
      <p>FactoryMind отметит потерю связи, если после последнего принятого сообщения пройдёт больше заданного времени. После включения действует один полный интервал ожидания.</p>
      <label className="health-toggle"><input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />Контролировать своевременность телеметрии</label>
      <label>Допустимый интервал, секунд<input type="number" min="10" max="2592000" disabled={!enabled} value={seconds} onChange={(event) => setSeconds(event.target.value)} /></label>
      {error && <div className="key-message key-error">{error}</div>}
      <footer><button className="secondary-button" type="button" onClick={onClose}>Отмена</button><button className="primary-button" type="button" disabled={saving || (enabled && (Number(seconds) < 10 || Number(seconds) > 2592000))} onClick={() => void save()}>{saving ? "Сохраняем…" : "Сохранить"}</button></footer>
    </section>
  </div>;
}
