// 严格列出发布文件，禁止把源码工作区、聊天数据、密钥或本机快捷方式放入安装包。
module.exports={
 appId:'com.chatloom.desktop',productName:'ChatLoom',asar:true,
 electronDist:'node_modules/electron/dist',
 directories:{output:'../../release/windows'},
 files:['dist/**/*','electron/**/*.cjs','package.json'],
 extraResources:[
  {from:'../../build/windows/backend/chatloom-backend',to:'backend',filter:['**/*']},
  {from:'../../build/windows/licenses',to:'licenses',filter:['**/*']}
 ],
 electronLanguages:['zh-CN','en-US'],
 artifactName:'ChatLoom-Setup-${version}-${arch}.${ext}',
 win:{target:[{target:'nsis',arch:['x64']}],signAndEditExecutable:false},
 nsis:{oneClick:false,perMachine:false,allowToChangeInstallationDirectory:true,
       installerLanguages:['zh_CN','en_US'],
       license:'../../LICENSE',
       createDesktopShortcut:true,createStartMenuShortcut:true,shortcutName:'聊知 ChatLoom',
       deleteAppDataOnUninstall:false,runAfterFinish:true},
 publish:null
};
