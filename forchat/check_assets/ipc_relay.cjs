// This launcher runs inside the candidate's Windows AppContainer.
// fork() allocates a libuv IPC endpoint outside its LOCAL namespace. Keep the
// candidate's main adapter in this container and bridge its LOCAL socket to stdio.
const net = require("node:net");
const {spawn} = require("node:child_process");
const {randomUUID} = require("node:crypto");
const path = require("node:path");

const pipe = "\\\\.\\pipe\\LOCAL\\forchat-native-" + randomUUID();
const server = net.createServer();
let child;
const timer = setTimeout(() => end(2), 150000);
function end(code) {
  clearTimeout(timer);
  if (child && child.exitCode === null) child.kill();
  process.exit(code);
}
server.on("error", err => { console.error(err.message); end(1); });
server.once("connection", socket => {
  server.close();
  socket.on("error", err => { console.error(err.message); end(1); });
  process.stdin.pipe(socket);
  socket.pipe(process.stdout);
});
server.listen(pipe, () => {
  child = spawn(process.execPath, ["--preserve-symlinks", "--preserve-symlinks-main",
    path.resolve(process.argv[2]), "main", pipe], {
    windowsHide:true, stdio:["ignore","ignore","inherit"],
  });
  child.on("error", err => { console.error(err.message); end(1); });
  child.on("exit", code => {
    clearTimeout(timer);
    process.stdin.destroy();
    server.close();
    process.exitCode = code ?? 1;
  });
});
