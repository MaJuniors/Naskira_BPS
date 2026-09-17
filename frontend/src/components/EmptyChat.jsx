import React from "react";
import { Sparkles } from "lucide-react";

export default function EmptyChat() {
  return (
    <div className="empty-chat">
      <div className="empty-chat-icon">
        <Sparkles size={22} />
      </div>
      <p className="empty-chat-greeting">
        Halo, saya dapat membantu memeriksa kesalahan dan standardisasi publikasi
        BPS. Unggah publikasi PDF, kemudian sampaikan bagian yang ingin diperiksa.
      </p>

    </div>
  );
}
