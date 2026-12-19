const { execFileSync } = require('node:child_process');
const { cpSync, mkdirSync } = require('node:fs');
const { join } = require('node:path');

const webRoot = join(__dirname, '..');
const modules = process.env.CORVUS_NODE_MODULES || join(webRoot, 'node_modules');
const staticRoot = join(webRoot, 'static');
const libraries = [
    { name: 'htmx.org', folder: 'htmx', assets: ['dist/htmx.min.js'] },
    { name: 'd3', folder: 'd3', assets: ['dist/d3.min.js'] },
    // MathJax loads additional components and fonts relative to its script.
    { name: 'mathjax', folder: 'mathjax', assets: ['es5'] },
];

for (const { name, folder, assets } of libraries) {
    const source = join(modules, name);
    const destination = join(staticRoot, 'vendor', folder);
    mkdirSync(destination, { recursive: true });
    for (const asset of [...assets, 'LICENSE']) {
        cpSync(join(source, asset), join(destination, asset), { recursive: true });
    }
}

mkdirSync(join(staticRoot, 'css'), { recursive: true });
execFileSync(process.execPath, [
    join(modules, 'tailwindcss', 'lib', 'cli.js'),
    '-i', './static_src/input.css', '-o', './static/css/tailwind.css', '--minify',
], { cwd: webRoot, stdio: 'inherit' });
