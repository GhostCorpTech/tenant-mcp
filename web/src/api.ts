import type { StreamEvent } from "./types";

const STORE = "access-key";

export class ApiError extends Error {
  constructor(
    readonly code: string,
    readonly diagnosticId?: string,
  ) {
    super(code);
  }
}

/** The key arrives in the URL fragment, which browsers do not send to servers. */
export function takeKeyFromUrl(): void {
  const query = location.hash.split("?")[1];
  const key = query && new URLSearchParams(query).get("key");
  if (key) {
    sessionStorage.setItem(STORE, key);
    history.replaceState(null, "", location.pathname);
  }
}

export const savedKey = () => sessionStorage.getItem(STORE);
export const saveKey = (key: string) => sessionStorage.setItem(STORE, key);
export const forgetKey = () => sessionStorage.removeItem(STORE);

async function send(path: string, body?: unknown, signal?: AbortSignal): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: {
        Authorization: `Bearer ${savedKey() ?? ""}`,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("network");
  }
  if (!response.ok) {
    const problem = await response.json().catch(() => ({}));
    throw new ApiError(problem.error ?? `http_${response.status}`, problem.diagnostic_id);
  }
  return response;
}

export async function request<T>(path: string, body?: unknown): Promise<T> {
  return (await send(path, body)).json() as Promise<T>;
}

/** Reads server-sent events from a POST, which EventSource cannot do. */
export async function stream(
  path: string,
  body: unknown,
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
): Promise<void> {
  const response = await send(path, body, signal);
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const events = buffer.split("\n\n");
    buffer = events.pop()!;
    for (const event of events) {
      if (event.startsWith("data: ")) onEvent(JSON.parse(event.slice(6)) as StreamEvent);
    }
  }
}
