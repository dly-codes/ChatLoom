// 使用真实Response对象验证服务错误，不启动Electron或读取个人数据。
const test=require('node:test');const assert=require('node:assert/strict');
const {readApiResponse}=require('../apps/desktop/electron/api_response.cjs');
test('纯文本500响应返回HTTP提示而不是JSON解析异常',async()=>{
  await assert.rejects(()=>readApiResponse(new Response('Internal Server Error',{status:500})),error=>error.message.includes('HTTP 500')&&!error.message.includes('Unexpected token'));
});
test('数据库忙碌JSON保留后端可读说明',async()=>{
  await assert.rejects(()=>readApiResponse(new Response(JSON.stringify({detail:'数据库忙碌，请稍后重试'}),{status:503})),/数据库忙碌/);
});
test('合法成功JSON和空值错误响应均可处理',async()=>{
  assert.deepEqual(await readApiResponse(new Response(JSON.stringify({items:[]}))),{items:[]});
  assert.equal(await readApiResponse(new Response('null')),null);
  await assert.rejects(()=>readApiResponse(new Response('null',{status:500})),/HTTP 500/);
});
