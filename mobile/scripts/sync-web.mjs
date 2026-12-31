import { cp, readFile, rm, writeFile } from "node:fs/promises";

const source = new URL("../../app/static/", import.meta.url);
const destination = new URL("../www/", import.meta.url);

await rm(destination, { recursive: true, force: true });
await cp(source, destination, { recursive: true });

for (const name of ["index.html", "manifest.webmanifest"]) {
  const file = new URL(name, destination);
  const source = await readFile(file, "utf8");
  await writeFile(file, source.replaceAll('"/static/', '"./').replaceAll('"/manifest.webmanifest"', '"./manifest.webmanifest"'));
}
