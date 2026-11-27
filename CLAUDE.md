
The following script can be used in the Dev Console of the web browser when using the playground to download the compiled output:
```
const m = await import('/pkg/ironplc_playground.js');
await m.default();
const src = document.getElementById('editor').value;
const res = JSON.parse(m.compile(src, "", "", ""));
if (!res.ok) { console.log(res.diagnostics); throw new Error("compile failed"); }
const bytes = Uint8Array.from(atob(res.bytecode), c => c.charCodeAt(0));
const a = Object.assign(document.createElement('a'), {
  href: URL.createObjectURL(new Blob([bytes])), download: 'program.iplc' });
a.click();
```