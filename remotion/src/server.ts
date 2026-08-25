import express, { Request, Response } from "express";
import path from "path";
import os from "os";
import fs from "fs";
import { bundle } from "@remotion/bundler";
import { renderMedia, selectComposition } from "@remotion/renderer";
import { LessonProps } from "./types";

const app = express();
app.use(express.json({ limit: "10mb" }));

const PORT = parseInt(process.env.PORT || "3001", 10);

app.post("/render", async (req: Request, res: Response) => {
  const { scenePlans = [], assets = {}, editPlan = null } = req.body as LessonProps & {
    scenePlans?: unknown;
    assets?: unknown;
    editPlan?: unknown;
  };

  const tsStr = String(Date.now());
  const outFile = path.join(os.tmpdir(), `lesson_${tsStr}.mp4`);

  // Pass MinIO presigned URLs straight through. Remotion fetches them itself
  // from inside the headless browser (the docker network resolves minio:9000).
  const props: LessonProps = {
    scenePlans: (scenePlans as LessonProps["scenePlans"]) ?? [],
    assets: (assets as Record<string, string>) ?? {},
    editPlan: (editPlan as LessonProps["editPlan"]) ?? null,
  };
  console.log(`/render: ${Object.keys(props.assets).length} assets, ${props.scenePlans.length} scenes`);

  try {
    const bundleLocation = await bundle({
      entryPoint: path.resolve(__dirname, "Root.tsx"),
    });

    const inputProps = props as unknown as Record<string, unknown>;

    const composition = await selectComposition({
      serveUrl: bundleLocation,
      id: "Lesson",
      inputProps,
      timeoutInMilliseconds: 300000,
    });

    await renderMedia({
      composition,
      serveUrl: bundleLocation,
      codec: "h264",
      outputLocation: outFile,
      inputProps,
      timeoutInMilliseconds: 600000,
      concurrency: 4,
    });

    const videoBuffer = fs.readFileSync(outFile);
    res.set("Content-Type", "video/mp4");
    res.send(videoBuffer);
  } catch (err) {
    console.error("Render error:", err);
    res.status(500).json({ error: String(err) });
  } finally {
    if (fs.existsSync(outFile)) fs.unlinkSync(outFile);
  }
});

app.get("/health", (_req: Request, res: Response) => {
  res.json({ status: "ok" });
});

app.listen(PORT, () => {
  console.log(`Remotion render server listening on :${PORT}`);
});
