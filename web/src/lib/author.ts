import { signedIn } from "./auth";
import { prefs } from "./prefs";

/** Who to record with a change. Signed in, nobody: the server records the user. */
export const author = () => (signedIn() ? null : prefs.get("author")?.trim() || null);
