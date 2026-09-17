import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { CheckCircle2, Info, TriangleAlert } from "lucide-react";

const ToastContext = createContext(null);

const ICONS = {
  info: Info,
  success: CheckCircle2,
  warning: TriangleAlert,
};

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([]);
  const counter = useRef(0);

  const showToast = useCallback((message, type = "info") => {
    const id = counter.current++;
    setToasts((prev) => [...prev, { id, message, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3200);
  }, []);

  return (
    <ToastContext.Provider value={{ showToast }}>
      {children}
      <div className="toast-stack">
        {toasts.map((t) => {
          const Icon = ICONS[t.type] || Info;
          return (
            <div className={`toast toast-${t.type}`} key={t.id}>
              <Icon size={16} />
              <span>{t.message}</span>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast harus digunakan di dalam ToastProvider");
  return ctx;
}

/** Helper untuk aksi yang belum tersedia pada tahap prototype. */
export function notAvailableMessage(featureName) {
  return `${featureName} akan tersedia setelah backend diintegrasikan.`;
}
