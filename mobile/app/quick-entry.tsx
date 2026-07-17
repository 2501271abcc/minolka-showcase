import { useRouter } from "expo-router";
import { useState } from "react";
import { Button, StyleSheet, Text, TextInput, View } from "react-native";

import { createTask } from "../lib/api-client";

// S2 クイック入力（モーダル）。
// 「思ったことをそのまま話してください」の自由文1本のみ。
// 保存時はAI呼び出しなし・classification_status='pending'として保存する
// （requirements.md「AI呼び出しタイミング」、POST /tasksが担う）。
export default function QuickEntryScreen() {
  const router = useRouter();
  const [text, setText] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSave() {
    const title = text.trim();
    if (!title) return;

    setError(null);
    setIsSubmitting(true);
    try {
      await createTask(title);
      router.back();
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存に失敗しました。");
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <View style={styles.screen}>
      <Text style={styles.heading}>思ったことをそのまま話してください</Text>
      <TextInput
        style={styles.input}
        multiline
        placeholder="例: 明日までに企画書を提出する"
        value={text}
        onChangeText={setText}
        autoFocus
      />
      <Text style={styles.hint}>
        締切や所要時間、やる気などを書くと、より合った提案ができます（入力は必須ではありません）
      </Text>
      {error ? <Text style={styles.error}>{error}</Text> : null}
      <Button
        title={isSubmitting ? "保存中…" : "保存する"}
        onPress={handleSave}
        disabled={isSubmitting || !text.trim()}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#fff", padding: 16, gap: 12 },
  heading: { fontSize: 16, fontWeight: "500" },
  input: {
    flex: 1,
    borderWidth: 1,
    borderColor: "#e2e2e2",
    borderRadius: 8,
    padding: 12,
    fontSize: 15,
    textAlignVertical: "top",
  },
  hint: { fontSize: 12, color: "#777" },
  error: { color: "#c0392b", fontSize: 13 },
});
