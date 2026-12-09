import React from "react";
import ChatPage from "./pages/ChatPage.jsx";
import { ToastProvider } from "./context/ToastContext.jsx";

export default function App() {
  return (
    <ToastProvider>
      <ChatPage />
    </ToastProvider>
  );
}
