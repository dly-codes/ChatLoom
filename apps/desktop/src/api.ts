export interface Account{id:string;display_name:string;native_id:string;version:string;online:boolean|null;supported:boolean;note:string}
export interface Chat{id:string;native_id:string;name:string;kind:string;pinned:boolean;summary:string;activity_time:number;unread:number}
export interface Message{id:string;conversation_id:string;sender_name:string;sent_at:number;kind:string;text:string;presentation:{kind:string;text:string;quote?:{sender:string;text:string}}}
export interface Page{items:Message[];has_more:boolean;next_cursor:string|null}
export interface Job{id:string;account_id:string;status:string;progress:{messages_scanned?:number;conversation?:string};error:string|null}
export interface Event{event_id:number;account_id:string;event_type:string;payload:any}
declare global{interface Window{chatloom:{request:(path:string,options?:{method?:string;body?:unknown})=>Promise<any>;onEvent:(fn:(event:Event)=>void)=>()=>void}}}
export const api=<T,>(path:string,options?:{method?:string;body?:unknown}):Promise<T>=>window.chatloom.request(path,options);
