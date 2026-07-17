import { useFocusEffect, useRouter } from "expo-router";
import { useCallback, useMemo, useState } from "react";
import { Button, FlatList, StyleSheet, Text, TextInput, View } from "react-native";

import { listTasks } from "../../lib/api-client";
import type { TaskRecord } from "../../types/task";

const STATUS_LABEL: Record<TaskRecord["classification_status"], string> = {
  pending: "未整理",
  classifying: "整理中",
  classified: "整理済み",
  failed: "整理失敗",
};

// S9 一覧: タスク／メモ／アイデアの一覧・検索・フィルタ。
// 検索・フィルタは未実装（今回のスコープ外）、実データ取得のみ接続する。
export default function ListScreen() {
  const router = useRouter();
  const [tasks, setTasks] = useState<TaskRecord[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const pendingCount = useMemo(
    () => tasks.filter((t) => t.classification_status === "pending").length,
    [tasks]
  );

  useFocusEffect(
    useCallback(() => {
      let cancelled = false;
      setIsLoading(true);
      listTasks()
        .then((data) => {
          if (!cancelled) setTasks(data);
        })
        .catch((e) => {
          if (!cancelled) setError(e instanceof Error ? e.message : "取得に失敗しました。");
        })
        .finally(() => {
          if (!cancelled) setIsLoading(false);
        });
      return () => {
        cancelled = true;
      };
    }, [])
  );

  return (
    <View style={styles.screen}>
      <Text style={styles.heading}>一覧</Text>
      {pendingCount > 0 ? (
        <View style={[styles.card, styles.warningCard]}>
          <Text style={styles.cardText}>未整理タスクが{pendingCount}件あります</Text>
          <Button title="今すぐ整理する" onPress={() => router.push("/organize")} />
        </View>
      ) : null}
      <TextInput style={styles.search} placeholder="検索（未実装）" editable={false} />
      {error ? <Text style={styles.error}>{error}</Text> : null}
      {!isLoading && tasks.length === 0 && !error ? (
        <Text style={styles.placeholder}>まだタスク・メモ・アイデアがありません。</Text>
      ) : null}
      <FlatList
        data={tasks}
        keyExtractor={(item) => item.id}
        renderItem={({ item }) => (
          <View style={styles.row}>
            <Text style={styles.title}>{item.title}</Text>
            <Text style={styles.meta}>
              {STATUS_LABEL[item.classification_status]}
              {item.due_date ? ` ・ 締切: ${item.due_date}` : ""}
            </Text>
          </View>
        )}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#fff", padding: 16, gap: 12 },
  heading: { fontSize: 22, fontWeight: "500" },
  search: {
    borderWidth: 1,
    borderColor: "#e2e2e2",
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 8,
    fontSize: 14,
  },
  placeholder: { fontSize: 13, color: "#777" },
  error: { color: "#c0392b", fontSize: 13 },
  card: {
    borderRadius: 12,
    borderWidth: 1,
    borderColor: "#e2e2e2",
    padding: 12,
    gap: 6,
  },
  warningCard: { borderColor: "#f0b429", backgroundColor: "#fff8e6" },
  cardText: { fontSize: 13, color: "#555" },
  row: {
    paddingVertical: 10,
    borderBottomWidth: 1,
    borderBottomColor: "#f0f0f0",
    gap: 2,
  },
  title: { fontSize: 15 },
  meta: { fontSize: 12, color: "#777" },
});
