// 清空开发环境搜索路径，避免冻结程序误借用本机Python、Conda或外部DLL。
const path=require('node:path'),{spawnSync}=require('node:child_process');
const executable=path.resolve(process.argv[2]||'build/windows/backend/chatloom-backend/chatloom-backend.exe');
const env={...process.env,PATH:[path.join(process.env.SystemRoot,'System32'),process.env.SystemRoot].join(';')};
for(const key of Object.keys(env))if(/^PYTHON(?:HOME|PATH)$/i.test(key))delete env[key];
const result=spawnSync(executable,['--self-check'],{cwd:path.dirname(executable),env,windowsHide:true,encoding:'utf-8',timeout:90000});
if(result.stdout)process.stdout.write(result.stdout);if(result.stderr)process.stderr.write(result.stderr);
if(result.error){console.error(result.error.message);process.exitCode=1;}else process.exitCode=result.status===0?0:1;
