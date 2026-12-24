"""独立后端入口；冻结程序先处理子进程引导，再加载本机服务。"""
import multiprocessing
import sys

if __name__ == '__main__':
    multiprocessing.freeze_support()
    if sys.argv[1:] == ['--self-check']:
        from chatloom.api.self_check import run
        run()
    else:
        from chatloom.api.server import main
        main()
