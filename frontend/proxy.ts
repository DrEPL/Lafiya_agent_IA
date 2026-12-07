// Renvoie vers /login une page demandée sans cookie de session (ADR-027).
// Simple confort d'affichage : l'API reste seule juge de l'accès, et une
// session expirée est détectée par la réponse 401 de l'API (lib/api.ts).
import { NextResponse, type NextRequest } from "next/server";

const SESSION_COOKIE = "review_session";

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  if (pathname === "/login" || request.cookies.has(SESSION_COOKIE)) {
    return NextResponse.next();
  }
  const login = new URL("/login", request.url);
  login.searchParams.set("next", pathname + search);
  return NextResponse.redirect(login);
}

export const config = {
  // Ni l'API (réécrite vers FastAPI), ni les fichiers de Next.js
  matcher: ["/((?!api/|_next/static|_next/image|favicon.ico).*)"],
};
