import { useEffect, useState } from "react";

/** Seconds until the next Daily Breach (UTC midnight, matching the server's day boundary). */
export function secondsToNextDaily(now: Date = new Date()): number {
  const midnight = new Date(now);
  midnight.setUTCHours(24, 0, 0, 0);
  return Math.max(0, Math.floor((midnight.getTime() - now.getTime()) / 1000));
}

/** Live seconds-to-next-Daily, ticking once a second. */
export function useNextDailyCountdown(): number {
  const [seconds, setSeconds] = useState(() => secondsToNextDaily());
  useEffect(() => {
    const t = setInterval(() => setSeconds(secondsToNextDaily()), 1000);
    return () => clearInterval(t);
  }, []);
  return seconds;
}
