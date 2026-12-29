import type { AuthSession } from "@/lib/types";

const keys = {
  userId: "learnflow.userId",
  session: "learnflow.session",
  quiz: "learnflow.quiz",
  result: "learnflow.quizResult",
  auth: "learnflow.auth",
};

function readJson<T>(key: string): T | null {
  if (typeof window === "undefined") return null;
  const raw = window.localStorage.getItem(key);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

export const storage = {
  getUserId: () => readJson<AuthSession>(keys.auth)?.user_id ?? null,
  getAuth: () => readJson<AuthSession>(keys.auth),
  getAccessToken: () => readJson<AuthSession>(keys.auth)?.access_token ?? null,
  saveUserId(userId: string) {
    window.localStorage.setItem(keys.userId, userId);
  },
  saveAuth(auth: AuthSession) {
    window.localStorage.setItem(keys.auth, JSON.stringify(auth));
    this.saveUserId(auth.user_id);
  },
  clearAuth(options?: { preserveChat?: boolean }) {
    const userId = this.getUserId();
    if (userId && !options?.preserveChat) window.sessionStorage.removeItem(`learnflow.chat.${userId}`);
    Object.values(keys).forEach((key) => window.localStorage.removeItem(key));
  },
};
