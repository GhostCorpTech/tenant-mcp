import { createContext, useContext } from "react";
import { ApiError } from "./api";
import { type Texts, texts } from "./i18n";
import type { Locale } from "./types";

export const Language = createContext<Locale>("en");

export function useTexts(): Texts {
  return texts[useContext(Language)];
}

export function explain(t: Texts, error: unknown): string {
  if (error instanceof ApiError) {
    const text = t.errors[error.code] ?? `${t.errors.internal} (${error.code})`;
    return error.diagnosticId ? `${text} ${t.diagnostic}: ${error.diagnosticId}` : text;
  }
  return t.errors.internal!;
}
