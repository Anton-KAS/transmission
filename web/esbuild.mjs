import * as esbuild from 'esbuild';
import { cp, mkdir } from 'node:fs/promises';
import * as process from 'node:process';
import { sassPlugin } from 'esbuild-sass-plugin';

const folders = process.argv.includes('--download-folders');
const output = folders ? '../build/web-folders' : './public_html';
if (folders) {
  await mkdir(output, { recursive: true });
  await cp('public_html/index.html', `${output}/index.html`);
  await cp('public_html/images', `${output}/images`, { recursive: true });
}

const ctx = await esbuild.context({
  bundle: true,
  define: { 'import.meta.downloadFolders': String(folders) },
  entryPoints: ['./src/main.js'],
  legalComments: 'external',
  loader: {
    '.png': 'dataurl',
    '.svg': 'dataurl',
  },
  minify: true,
  outfile: `${output}/transmission-app.js`,
  plugins: [sassPlugin()],
  sourcemap: true,
});

if (process.env.DEV) {
  await ctx.watch();
  console.log('watching...');
} else {
  await ctx.rebuild();
  ctx.dispose();
}
