import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

/** Seconds until the next Daily Breach (UTC midnight, matching the server's day boundary). */
export function secondsToNextDaily(now: Date = new Date()): number {
  const midnight = new Date(now);
  midnight.setUTCHours(24, 0, 0, 0);
  return Math.max(0, Math.floor((midnight.getTime() - now.getTime()) / 1000));
}

export function CountdownClock({ seconds }: { seconds: number }) {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = seconds % 60;
  return (
    <span className="font-mono text-cyan-400 tabular-nums">
      {String(h).padStart(2, "0")}:{String(m).padStart(2, "0")}:{String(s).padStart(2, "0")}
    </span>
  );
}

export function useNextDailyCountdown(): number {
  const [seconds, setSeconds] = useState(() => secondsToNextDaily());
  useEffect(() => {
    const t = setInterval(() => setSeconds(secondsToNextDaily()), 1000);
    return () => clearInterval(t);
  }, []);
  return seconds;
}

/**
 * Phase 5 session-length rule (spec §7): a run ends on one clear next step
 * plus the countdown to tomorrow's Daily, not an open-ended menu. One
 * primary action, so the session has a natural stopping point.
 */
export default function OneMoreRun({ dailyDone = false }: { dailyDone?: boolean }) {
  const seconds = useNextDailyCountdown();
  return (
    <div className="w-full max-w-sm mx-auto rounded-lg border border-white/10 bg-white/[0.02] px-4 py-4 text-center" data-testid="one-more-run">
      <p className="text-sm text-white font-bold mb-3">One more run?</p>
      <Link
        to="/scenarios"
        className="block w-full py-3 rounded bg-phosphor hover:bg-amber-400 text-void font-bold text-sm tracking-wide transition-colors active:scale-95"
      >
        Run another case file
      </Link>
      <p className="mt-3 text-xs text-dim">
        {dailyDone ? (
          <>Next Daily Breach in <CountdownClock seconds={seconds} /></>
        ) : (
          <>
            <Link to="/daily" className="underline hover:text-white">Today's Daily</Link>
            {" · next one in "}
            <CountdownClock seconds={seconds} />
          </>
        )}
      </p>
    </div>
  );
}
