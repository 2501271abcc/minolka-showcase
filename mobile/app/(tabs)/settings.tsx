import { Button, StyleSheet, Text, View } from "react-native";

import { useAuth } from "../../lib/auth-context";

// S12 設定: 余った時間の使い道・通知時刻のひな形。
// 保護枠%は参考表示のみ（変更は今日の計画提案(S5)内で行う。docs/ui-ia.md参照）。
// ログアウトボタンは動作確認用の最小追加（設定画面本実装はスコープ外）。
export default function SettingsScreen() {
  const { signOut } = useAuth();

  return (
    <View style={styles.screen}>
      <Text style={styles.heading}>設定</Text>
      <View style={styles.row}>
        <Text style={styles.label}>余った時間の使い道</Text>
        <Text style={styles.value}>未設定（未接続）</Text>
      </View>
      <View style={styles.row}>
        <Text style={styles.label}>通知時刻</Text>
        <Text style={styles.value}>未設定（未接続）</Text>
      </View>
      <Button title="ログアウト" onPress={() => signOut()} />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#fff", padding: 16, gap: 16 },
  heading: { fontSize: 22, fontWeight: "500" },
  row: { gap: 2 },
  label: { fontSize: 14, fontWeight: "500" },
  value: { fontSize: 13, color: "#777" },
});
