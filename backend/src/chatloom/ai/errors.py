"""模型异常只展示可读类别，禁止把服务商响应正文或内部推理写入错误提示。"""
from pydantic_ai.exceptions import (
    ContentFilterError, ModelAPIError, ModelContextWindowExceededError,
    ModelHTTPError, ModelTimeoutError, ModelRequestTimeout, UnexpectedModelBehavior,
    OutputRetriesExceeded, OutputTokenLimitExceeded, ModelEmptyResponseError, ModelInvalidResponseError,
)

CONTENT_FILTER_MESSAGE = '模型服务因内容过滤终止了生成（content_filter）。已有进度已保留，本次未得到完整回答；未自动重试。'
MODEL_RESPONSE_MESSAGE = '模型服务返回异常响应，分析未完成。错误提示已省略服务商原始响应正文。'
TIMEOUT_MESSAGE = '模型分析超时，已有进度已保留，可点击「继续分析」手动继续；本次未自动重试，未返回的用量仍未知。'


def is_timeout_error(error):
    return isinstance(error, (TimeoutError, ModelTimeoutError, ModelRequestTimeout)) or (
        isinstance(error, ModelHTTPError) and error.status_code in (408, 504))


def is_saved_timeout(error):
    return error in ('The agent run timed out.', '模型服务响应超时，分析未完成。', TIMEOUT_MESSAGE)


def model_error_code(error):
    """诊断只记录稳定类别，不能保存异常响应正文。"""
    if isinstance(error, ContentFilterError):
        return 'content_filter'
    if is_timeout_error(error):
        return 'timeout'
    if isinstance(error, OutputTokenLimitExceeded):
        return 'output_length'
    if isinstance(error, OutputRetriesExceeded):
        return 'output_validation'
    if isinstance(error, ModelEmptyResponseError):
        return 'empty_response'
    if isinstance(error, ModelInvalidResponseError):
        return 'invalid_response'
    return 'model_error'


def public_model_error(error):
    """返回受控错误说明；本地业务校验错误仍沿用原有处理。"""
    if isinstance(error, ContentFilterError):
        return CONTENT_FILTER_MESSAGE
    if is_timeout_error(error):
        return TIMEOUT_MESSAGE
    if isinstance(error, ModelContextWindowExceededError):
        return '模型单次上下文窗口不足，分析未完成。增加累计 Token 预算不能扩大单次上下文窗口。'
    if isinstance(error, OutputTokenLimitExceeded):
        return '模型单次输出达到长度上限，未返回可用的完整结果。'
    if isinstance(error, OutputRetriesExceeded):
        return '模型输出未通过结果校验，未采纳为完整分析结果。'
    if isinstance(error, ModelEmptyResponseError):
        return '模型正常返回但没有可用的回答正文，分析未完成。'
    if isinstance(error, ModelInvalidResponseError):
        return '模型响应格式不符合接口约定，分析未完成。'
    if isinstance(error, ModelHTTPError):
        status = error.status_code
        reason = {401: '认证失败，请检查模型密钥', 403: '服务拒绝访问',
                  404: '接口或模型不存在', 429: '请求限流或服务额度不足'}.get(status, '服务未能完成请求')
        return f'模型服务 HTTP {status}：{reason}。'
    if isinstance(error, (ModelAPIError, UnexpectedModelBehavior)):
        return MODEL_RESPONSE_MESSAGE
    if getattr(error, 'body', None) is not None:
        return MODEL_RESPONSE_MESSAGE
    return None


def public_saved_error(error):
    """兼容旧历史里的整段响应，仅在展示时脱敏，不修改个人数据库。"""
    if not error:
        return error
    if is_saved_timeout(error):
        return TIMEOUT_MESSAGE
    if error.startswith('Content filter triggered') or error == CONTENT_FILTER_MESSAGE:
        return CONTENT_FILTER_MESSAGE
    if 'body:' in error and any(marker in error for marker in
            ('provider_response_id', 'reasoning_content', 'part_kind', 'api_key', 'protected_key')):
        return MODEL_RESPONSE_MESSAGE
    return error
