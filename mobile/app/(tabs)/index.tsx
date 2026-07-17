import { useFocusEffect, useRouter } from "expo-router";
import { useCallback, useState } from "react";
import { Button, ScrollView, StyleSheet, Text, View } from "react-native";

import { listTasks } from "../../lib/api-client";

// S1 ホーム（docs/ui-ia.md 2-1節のカード構成のひな形）。
// 表示順: 未整理タスク警告 → メインCTA → 今日の内訳 → 継続状況 → 週間前進(プレースホルダー)
// 「未整理タスク警告」カードのみ実データ接続済み。他はPhase 3以降で対応する。
export default function HomeScreen() {
  const router = useRouter();
  const [pendingCount, setPendingCount] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  useFocusEffect(
    useCallback(() => {
      let cancelled = false;
      listTasks()
        .then((tasks) => {
          if (cancelled) return;
          setPendingCount(tasks.filter((t) => t.classification_status === "pending").length);
        })
        .catch((e) => {
          if (!cancelled) setError(e instanceof Error ? e.message : "取得に失敗しました。");
        });
      return () => {
        cancelled = true;
      };
    }, [])
  );

  return (
    <ScrollView style={styles.screen} contentContainerStyle={styles.content}>
      <Text style={styles.heading}>ホーム</Text>

      {pendingCount !== null && pendingCount > 0 ? (
        <View style={[styles.card, styles.warningCard]}>
          <Text style={styles.cardTitle}>未整理タスクが{pendingCount}件あります</Text>
          <Button title="今すぐ整理する" onPress={() => router.push("/organize")} />
        </View>
      ) : null}
      {error ? (
        <View style={[styles.card, styles.warningCard]}>
          <Text style={styles.cardTitle}>取得エラー</Text>
          <Text style={styles.cardBody}>{error}</Text>
        </View>
      ) : null}

      <View style={styles.card}>
        <Text style={styles.cardTitle}>今日の計画を始める</Text>
        <Text style={styles.cardBody}>（メインCTA。まだ機能は接続していません）</Text>
      </View>

      <View style={styles.card}>
        <Text style={styles.cardTitle}>今日の内訳</Text>
        <Text style={styles.cardBody}>締切型◯件・意欲型◯件（プレースホルダー）</Text>
      </View>

      <View style={styles.card}>
        <Text style={styles.cardTitle}>継続状況</Text>
        <Text style={styles.cardBody}>◯日連続で記録しています（プレースホルダー）</Text>
      </View>

      <View style={styles.card}>
        <Text style={styles.cardTitle}>週間前進</Text>
        <Text style={styles.cardBody}>
          記録を続けると、ここに週の前進が表示されます（Phase 4実装後）
        </Text>
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#fff" },
  content: { padding: 16, paddingBottom: 100, gap: 12 },
  heading: { fontSize: 22, fontWeight: "500", marginBottom: 4 },
  card: {
    borderRadius: 12,
    borderWidth: 1,
    borderColor: "#e2e2e2",
    padding: 14,
    gap: 4,
  },
  warningCard: {
    borderColor: "#f0b429",
    backgroundColor: "#fff8e6",
  },
  cardTitle: { fontSize: 15, fontWeight: "500" },
  cardBody: { fontSize: 13, color: "#555" },
});
