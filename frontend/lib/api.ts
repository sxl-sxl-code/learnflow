import type {
  AuthSession,
  AgentRun,
  AgentRequest,
  ConceptGraph,
  LearningSession,
  Mastery,
  Memory,
  Quiz,
  QuizResult,
  Resource,
  Review,
} from "@/lib/types";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8010/api/v1";

type ApiErrorBody = { detail?: string | Array<{ msg?: string }> };

export class ApiError extends Error {
  constructor(message: string, public readonly status: number) {
    super(message);
    this.name = "ApiError";
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const isFormData = init?.body instanceof FormData;
  const auth = typeof window === "undefined" ? null : window.localStorage.getItem("learnflow.auth");
  let token: string | null = null;
  if (auth) {
    try { token = (JSON.parse(auth) as AuthSession).access_token; } catch { token = null; }
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init?.body && !isFormData ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    let body: ApiErrorBody = {};
    try {
      body = (await response.json()) as ApiErrorBody;
    } catch {
      // The status text remains a useful fallback for non-JSON failures.
    }
    const detail = typeof body.detail === "string" ? body.detail
      : Array.isArray(body.detail) ? body.detail.map((item) => item.msg ?? "参数不正确").join("；") : undefined;
    throw new ApiError(detail ?? `${response.status} ${response.statusText}`, response.status);
  }
  return response.json() as Promise<T>;
}

export const api = {
  resources() {
    return request<Resource[]>("/resources?completed_only=true&limit=100");
  },
  runAgent(payload: AgentRequest, requestId: string, signal?: AbortSignal) {
    return request<AgentRun>("/agent/runs", {
      method: "POST", body: JSON.stringify(payload),
      headers: { "Idempotency-Key": requestId }, signal,
    });
  },
  register(payload: { email: string; password: string; display_name: string }) {
    return request<AuthSession>("/auth/register", { method: "POST", body: JSON.stringify(payload) });
  },
  login(payload: { email: string; password: string }) {
    return request<AuthSession>("/auth/login", { method: "POST", body: JSON.stringify(payload) });
  },
  uploadPdf(file: File, payload: { paperId?: string; folder?: string; user_id?: string; display_name: string; title: string }) {
    const form = new FormData();
    form.append("file", file);
    if (payload.paperId) form.append("paper_id", payload.paperId);
    if (payload.folder) form.append("folder", payload.folder);
    form.append("display_name", payload.display_name);
    form.append("title", payload.title);
    if (payload.user_id) form.append("user_id", payload.user_id);
    return request<Resource>("/resources/pdf", { method: "POST", body: form });
  },
  ingestUrl(payload: { user_id?: string; display_name: string; url: string; title?: string; mode?: "tutorial" | "deep_dive" }) {
    return request<Resource>("/resources/url", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  retryResource(resourceId: string, userId: string) {
    return request<Resource>(`/resources/${resourceId}/retry`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    });
  },
  resource(resourceId: string) {
    return request<Resource>(`/resources/${resourceId}`);
  },
  createResourceSession(resourceId: string, userId: string) {
    return request<LearningSession>(`/resources/${resourceId}/learning-session`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    });
  },
  createSession(payload: {
    user_id?: string;
    display_name: string;
    title: string;
    content: string;
    source_type: "text" | "markdown";
  }) {
    return request<LearningSession>("/learning/sessions", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  generateQuiz(payload: {
    user_id: string;
    session_id: string;
    question_count: number;
  }) {
    return request<Quiz>("/quiz/generate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  submitQuiz(
    quizId: string,
    payload: { user_id: string; answers: { question_id: string; answer: string }[] },
  ) {
    return request<QuizResult>(`/quiz/${quizId}/submit`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  mastery(userId: string) {
    return request<Mastery[]>(`/mastery?user_id=${encodeURIComponent(userId)}`);
  },
  memory(userId: string) {
    return request<Memory[]>(`/memory?user_id=${encodeURIComponent(userId)}`);
  },
  review(userId: string) {
    return request<Review[]>(`/review/today?user_id=${encodeURIComponent(userId)}`);
  },
  conceptGraph(userId: string, signal?: AbortSignal) {
    return request<ConceptGraph>(`/concept-graph?user_id=${encodeURIComponent(userId)}`, { signal });
  },
};
