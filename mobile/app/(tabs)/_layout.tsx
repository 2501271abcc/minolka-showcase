import { Tabs, useRouter } from "expo-router";
import { Pressable, StyleSheet, Text, View } from "react-native";

// docs/ui-ia.md の「1. ナビゲーション構造」に対応するボトムタブ + 中央FAB。
// タブは「ホーム / 一覧 / 設定」の3つのみ。FABはタブではなく、
// どの画面からでもクイック入力(S2)モーダルを開くための独立ボタンとして
// タブバーの上に重ねて表示する。
export default function TabsLayout() {
  const router = useRouter();

  return (
    <View style={{ flex: 1 }}>
      <Tabs
        screenOptions={{
          headerShown: false,
          tabBarActiveTintColor: "#2f6fed",
        }}
      >
        <Tabs.Screen name="index" options={{ title: "ホーム" }} />
        <Tabs.Screen name="list" options={{ title: "一覧" }} />
        <Tabs.Screen name="settings" options={{ title: "設定" }} />
      </Tabs>

      {/* 中央FAB: どの画面からでもクイック入力を開く */}
      <Pressable
        style={styles.fab}
        onPress={() => router.push("/quick-entry")}
        accessibilityLabel="クイック入力を開く"
      >
        <Text style={styles.fabLabel}>+</Text>
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  fab: {
    position: "absolute",
    alignSelf: "center",
    bottom: 28,
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: "#2f6fed",
    alignItems: "center",
    justifyContent: "center",
    shadowColor: "#000",
    shadowOpacity: 0.2,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 2 },
    elevation: 4,
  },
  fabLabel: {
    color: "#fff",
    fontSize: 28,
    lineHeight: 30,
  },
});
