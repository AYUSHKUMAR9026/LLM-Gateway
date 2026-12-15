"use client";

import { useRouter } from "next/navigation";
import { useEffect, useTransition } from "react";

export function OverviewPolling({ intervalMs }: { intervalMs: number }) {
  const router = useRouter();
  const [isPending, startTransition] = useTransition();

  useEffect(() => {
    let timer: number | undefined;

    function scheduleRefresh() {
      window.clearInterval(timer);
      if (document.visibilityState !== "visible" || isPending) return;

      timer = window.setInterval(() => {
        if (document.visibilityState === "visible") {
          startTransition(() => router.refresh());
        }
      }, intervalMs);
    }

    scheduleRefresh();
    document.addEventListener("visibilitychange", scheduleRefresh);
    return () => {
      document.removeEventListener("visibilitychange", scheduleRefresh);
      window.clearInterval(timer);
    };
  }, [intervalMs, isPending, router, startTransition]);

  return null;
}
