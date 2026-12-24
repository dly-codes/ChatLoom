// 安装版必须使用随包后端，不能回落到开发机Python或受PYTHONPATH污染。
const assert=require('node:assert/strict');const path=require('node:path');
const {backendLaunch}=require('../apps/desktop/electron/backend_launch.cjs');
const params={resourcesPath:path.resolve('test-resources'),projectRoot:path.resolve('test-project'),dataDir:path.resolve('test-data'),demo:true,env:{CHATLOOM_PYTHON:'missing-python.exe',PYTHONHOME:'bad-home',PYTHONPATH:'bad-path',OTHER:'kept'}};
const packaged=backendLaunch({...params,packaged:true});
assert.equal(packaged.command,path.join(params.resourcesPath,'backend','chatloom-backend.exe'));
assert.deepEqual(packaged.args,['--data-dir',params.dataDir,'--demo']);
assert.equal(packaged.env.PYTHONHOME,undefined);assert.equal(packaged.env.PYTHONPATH,undefined);assert.equal(packaged.env.OTHER,'kept');
const source=backendLaunch({...params,packaged:false});assert.equal(source.command,'missing-python.exe');assert.deepEqual(source.args.slice(0,3),['-u','-m','chatloom.api.server']);
const mixed=backendLaunch({...params,packaged:true,env:{PythonHome:'bad',PythonPath:'bad'}});assert.equal(mixed.env.PythonHome,undefined);assert.equal(mixed.env.PythonPath,undefined);
const builder=require('../apps/desktop/electron-builder.cjs');assert.equal(builder.nsis.deleteAppDataOnUninstall,false);assert.deepEqual(builder.files,['dist/**/*','electron/**/*.cjs','package.json']);
console.log('PASS: packaged backend selection, isolated Python paths, allowlisted files and preserved user data');
