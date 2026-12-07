export default function Home() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center gap-4 px-6 py-16">
      <h1 className="font-heading text-2xl font-semibold">Lafiya, validation du corpus</h1>
      <p className="text-muted-foreground">
        Interface de relecture des documents du corpus par le référent médical. La connexion et
        la liste des documents arrivent dans les prochaines étapes.
      </p>
    </main>
  );
}
