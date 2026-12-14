"use client";

import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { Dialog } from "./dialog";

export function RequestDrawer({ children, returnTo }: { children: ReactNode; returnTo: string }) {
  const router = useRouter();
  const close = () => router.replace(returnTo);
  return <Dialog title="Request details" onClose={close} drawer>
    <div className="actions"><button onClick={close} className="secondary">Close details</button></div>
    {children}
  </Dialog>;
}
