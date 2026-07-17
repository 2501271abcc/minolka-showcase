import { Stack, useRootNavigationState, useRouter, useSegments } from "expo-router";
import { PropsWithChildren, useEffect } from "react";
import { ActivityIndicator, View } from "react-native";

import { AuthProvider, useAuth } from "../lib/auth-context";

// 未ログイン時は/loginへ、ログイン済みでlogin画面にいる場合は(tabs)へ誘導する
// ルートガード。useRootNavigationState().keyが立つ（Root Layoutのマウント完了）
// まではリダイレクトしない（expo-routerの既知のタイミング問題を避けるため）。
function AuthGate({ children }: PropsWithChildren) {
  const { session, isLoading } = useAuth();
  const segments = useSegments();
  const router = useRouter();
  const navigationState = useRootNavigationState();

  useEffect(() => {
    if (!navigationState?.key || isLoading) return;

    const inLoginRoute = segments[0] === "login";
    if (!session && !inLoginRoute) {
      router.replace("/login");
    } else if (session && inLoginRoute) {
      router.replace("/(tabs)");
    }
  }, [session, isLoading, segments, navigationState?.key]);

  if (isLoading) {
    return (
      <View style={{ flex: 1, alignItems: "center", justifyContent: "center" }}>
        <ActivityIndicator />
      </View>
    );
  }

  return <>{children}</>;
}

// アプリ全体のルートレイアウト。
// (tabs) がボトムタブ画面、quick-entry がFABから開くモーダル画面、
// login が未ログイン時の入口。
export default function RootLayout() {
  return (
    <AuthProvider>
      <AuthGate>
        <Stack screenOptions={{ headerShown: false }}>
          <Stack.Screen name="(tabs)" />
          <Stack.Screen name="login" />
          <Stack.Screen
            name="quick-entry"
            options={{
              presentation: "modal",
              headerShown: true,
              title: "クイック入力",
            }}
          />
          <Stack.Screen
            name="organize"
            options={{ headerShown: true, title: "まとめて整理" }}
          />
        </Stack>
      </AuthGate>
    </AuthProvider>
  );
}
