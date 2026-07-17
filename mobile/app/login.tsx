import { useState } from "react";
import { Button, StyleSheet, Text, TextInput, View } from "react-native";

import { useAuth } from "../lib/auth-context";

// ログイン画面。成功後の画面遷移は_layout.tsxのAuthGateがsession変化を検知して
// 自動的に行うため、ここではsignIn()を呼ぶだけでよい（二重遷移を避ける）。
export default function LoginScreen() {
  const { signIn } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  async function handleSubmit() {
    setError(null);
    setIsSubmitting(true);
    const { error: signInError } = await signIn(email.trim(), password);
    setIsSubmitting(false);
    if (signInError) {
      setError(signInError);
    }
  }

  return (
    <View style={styles.screen}>
      <Text style={styles.heading}>Minolkaにログイン</Text>
      <TextInput
        style={styles.input}
        placeholder="メールアドレス"
        value={email}
        onChangeText={setEmail}
        autoCapitalize="none"
        keyboardType="email-address"
      />
      <TextInput
        style={styles.input}
        placeholder="パスワード"
        value={password}
        onChangeText={setPassword}
        secureTextEntry
      />
      {error ? <Text style={styles.error}>{error}</Text> : null}
      <Button
        title={isSubmitting ? "ログイン中…" : "ログイン"}
        onPress={handleSubmit}
        disabled={isSubmitting || !email.trim() || !password}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: "#fff", padding: 16, gap: 12, justifyContent: "center" },
  heading: { fontSize: 20, fontWeight: "500", marginBottom: 8, textAlign: "center" },
  input: {
    borderWidth: 1,
    borderColor: "#e2e2e2",
    borderRadius: 8,
    padding: 12,
    fontSize: 15,
  },
  error: { color: "#c0392b", fontSize: 13 },
});
