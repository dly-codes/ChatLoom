// 源码启动使用项目环境，安装版只使用随包附带的独立后端。
const path=require('node:path');

function backendLaunch({packaged,resourcesPath,projectRoot,dataDir,demo,env=process.env}){
 const command=packaged?path.join(resourcesPath,'backend','chatloom-backend.exe'):(env.CHATLOOM_PYTHON||path.join(projectRoot,'.venv','Scripts','python.exe'));
 const args=packaged?[]:['-u','-m','chatloom.api.server'];
 args.push('--data-dir',dataDir);if(demo)args.push('--demo');
 // 避免开发机的Python路径和Conda环境污染独立程序的模块加载。
 const childEnv={...env,PYTHONIOENCODING:'utf-8'};
 if(packaged){for(const key of Object.keys(childEnv))if(/^PYTHON(?:HOME|PATH)$/i.test(key))delete childEnv[key];}
 return {command,args,cwd:packaged?path.dirname(command):projectRoot,env:childEnv};
}
module.exports={backendLaunch};
