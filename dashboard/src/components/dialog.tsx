"use client";

import { useEffect, useId, useRef, type ReactNode } from "react";

export function Dialog({ title, children, onClose, drawer }: { title: string; children: ReactNode; onClose: () => void; drawer?: boolean }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return <dialog className={drawer ? "drawer" : undefined} ref={dialogRef} aria-labelledby={titleId} onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <div className="stack">
      <h2 id={titleId}>{title}</h2>
      {children}
    </div>
  </dialog>;
}
