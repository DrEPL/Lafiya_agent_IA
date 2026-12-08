// Réponses simulées de l'API pour les tests : remplace l'adaptateur HTTP d'axios.
import { AxiosError, type AxiosResponse, type InternalAxiosRequestConfig } from "axios";

import { api } from "@/lib/api";

export interface FakeReply {
  status: number;
  data?: unknown;
}

export interface RecordedRequest {
  method: string;
  url: string;
  params?: unknown;
  data?: unknown;
  headers: Record<string, unknown>;
}

/** Répond à chaque requête par `reply(config)` et enregistre les requêtes. */
export function fakeApi(reply: (config: InternalAxiosRequestConfig) => FakeReply) {
  const requests: RecordedRequest[] = [];
  api.defaults.adapter = async (config) => {
    requests.push({
      method: (config.method ?? "get").toUpperCase(),
      url: config.url ?? "",
      params: config.params,
      data: typeof config.data === "string" ? JSON.parse(config.data) : config.data,
      headers: { ...config.headers },
    });
    const { status, data } = reply(config);
    const response: AxiosResponse = { data, status, statusText: "", headers: {}, config };
    if (status >= 400) {
      throw new AxiosError(`HTTP ${status}`, String(status), config, null, response);
    }
    return response;
  };
  return requests;
}

export const reviewer = {
  id: "r1",
  username: "drtest",
  display_name: "Dr Test",
  role: "medical_referent",
  can_decide: true,
};
