import { call, sdk, type Start, type Pairing } from "./api";

const key = (id: string) => "sopops.socket-pair." + id;

export function forgetPairing(id: string) {
  sessionStorage.removeItem(key(id));
}

export function pairingFor(id: string): Pairing | null {
  const saved = sessionStorage.getItem(key(id));
  if (!saved) return null;
  try {
    const p = JSON.parse(saved) as Pairing;
    if (p.id === id && Date.parse(p.expires_at) > Date.now()) return p;
  } catch {
    /* A fresh prompt replaces invalid tab data. */
  }
  forgetPairing(id);
  return null;
}

export async function requestPairing(
  workspace: string,
  options: Start | { id: string },
) {
  const result =
    "id" in options
      ? await call(
          sdk.renewGuidedPrompt({ path: { workspace, id: options.id } }),
        )
      : await call(sdk.startGuided({ path: { workspace }, body: options }));
  sessionStorage.setItem(key(result.id), JSON.stringify(result));
  return result;
}
