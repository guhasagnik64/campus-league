import React from "react";

export default function PlayerProfileScorecard({ player, drillResult }) {
  const active = drillResult || player;

  if (!active) {
    return (
      <div className="rounded-xl border border-slate-700 bg-slate-900/70 p-4 text-slate-200">
        <h3 className="text-base font-semibold">Player Scorecard</h3>
        <p className="mt-1 text-sm text-slate-400">
          No drill report available yet. Upload a drill video to generate measured metrics.
        </p>
      </div>
    );
  }

  const hasValue = (val) => val !== undefined && val !== null && val !== "";

  const score = hasValue(active.ovr_score) ? active.ovr_score : null;
  const passAcc = hasValue(active.raw_pass_acc) ? `${active.raw_pass_acc}%` : null;
  const speed = hasValue(active.raw_speed) ? `${active.raw_speed} km/h` : null;

  const parameters = Array.isArray(active.parameters) ? active.parameters : [];
  const statusLabel = active.status || active.analysis_status || (parameters.length > 0 ? "Completed" : "No data");

  return (
    <div className="rounded-xl border border-slate-700 bg-slate-900/80 p-4 text-slate-100 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold">
            {active.name || active.player_name || active.player_id || "Tracked Player"}
          </h3>
          <p className="text-xs text-slate-400">
            Drill: {active.drill_name || active.drill_type || "Unspecified"} • Status: {statusLabel}
          </p>
        </div>
        {active.badge && (
          <span className="rounded bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200">
            {active.badge}
          </span>
        )}
      </div>

      {active.error && (
        <div className="rounded-lg border border-amber-500/40 bg-amber-950/40 p-2.5 text-xs text-amber-200">
          Analysis note: {active.error}
        </div>
      )}

      <div className="grid grid-cols-3 gap-3 text-center">
        <div className="rounded-lg bg-slate-800/80 p-3">
          <div className="text-xs text-slate-400">Score</div>
          <div className="mt-1 text-lg font-bold">
            {score !== null ? score : <span className="text-sm font-normal text-slate-400">No data</span>}
          </div>
        </div>
        <div className="rounded-lg bg-slate-800/80 p-3">
          <div className="text-xs text-slate-400">Pass Acc</div>
          <div className="mt-1 text-lg font-bold">
            {passAcc !== null ? passAcc : <span className="text-sm font-normal text-slate-400">No data</span>}
          </div>
        </div>
        <div className="rounded-lg bg-slate-800/80 p-3">
          <div className="text-xs text-slate-400">Speed</div>
          <div className="mt-1 text-lg font-bold">
            {speed !== null ? speed : <span className="text-sm font-normal text-slate-400">No data</span>}
          </div>
        </div>
      </div>

      <div>
        <h4 className="text-sm font-semibold text-slate-200 mb-2">Drill Evaluation Parameters</h4>
        {parameters.length === 0 ? (
          <p className="text-xs text-slate-400">
            No per-parameter measurements returned for this run.
          </p>
        ) : (
          <ul className="space-y-2">
            {parameters.map((param, idx) => {
              const passed = String(param.status || "").toUpperCase() === "PASS";
              return (
                <li
                  key={param.key || param.name || idx}
                  className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-slate-100">
                      {param.label || param.name || `Parameter ${idx + 1}`}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 font-semibold ${
                        passed
                          ? "bg-emerald-950 text-emerald-300 border border-emerald-700/50"
                          : "bg-rose-950 text-rose-300 border border-rose-700/50"
                      }`}
                    >
                      {param.status || "NO DATA"}
                    </span>
                  </div>
                  <div className="text-slate-300">
                    Measured:{" "}
                    <strong>
                      {hasValue(param.value) ? `${param.value}${param.unit ? ` ${param.unit}` : ""}` : "No data"}
                    </strong>
                    {hasValue(param.target) ? ` • Target: ${param.target}` : ""}
                  </div>
                  {param.description && <p className="text-slate-400">{param.description}</p>}
                  {param.reason && <p className="text-slate-400 italic">{param.reason}</p>}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}