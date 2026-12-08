import { redirect } from "next/navigation";

// L'accueil est la liste des documents à relire
export default function Home() {
  redirect("/documents");
}
