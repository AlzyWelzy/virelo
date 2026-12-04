// SPDX-License-Identifier: AGPL-3.0-or-later
import { ChatView } from "@/components/chat/ChatView";

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <ChatView conversationId={id} />;
}
