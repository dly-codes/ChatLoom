// 统一解释本地服务响应，错误正文不是JSON时也提供可读提示。
async function readApiResponse(response){
  const text=await response.text();let data;
  try{data=JSON.parse(text);}catch{
    throw Error(response.ok?'本地服务返回格式异常，请重启客户端。':`本地服务请求失败（HTTP ${response.status}），请稍后重试或重启客户端。`);
  }
  if(!response.ok)throw Error(typeof data?.detail==='string'?data.detail:`本地服务请求失败（HTTP ${response.status}）`);
  return data;
}
module.exports={readApiResponse};
