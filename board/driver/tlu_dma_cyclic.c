/*
 * tlu_dma_cyclic.c - TLU Cyclic BD 环模式连续采集驱动
 *
 * 目标平台 : PetaLinux 2019.2 (linux-xlnx 2019.1, 内核 4.19), Zynq-7030
 * 硬件链路 : TLU(64bit AXIS) -> AXI DMA(SG, S2MM, 含 64bit 数据通道) -> DDR
 *             AXI DMA 基址 0x40400000, S2MM 中断 SPI#29, 单包 3072 字 TLAST
 *
 *
 * 设备树(system.dts 已有, 无需修改):
 *   tlu_dma_cyclic {
 *       compatible = "tlu,dma-cyclic";
 *       dmas = <&axi_dma_0 0>;        // 0 = chan_id, S2MM 通道
 *       dma-names = "rx";
 *   };
 *
 * 用户态接口 /dev/tlu_dma:
 *   ioctl TLUDMA_GET_INFO : 返回 period_size/num_periods/buf_len
 *   ioctl TLUDMA_START    : 启动(或停止后重启) Cyclic 传输
 *   ioctl TLUDMA_STOP     : dmaengine_terminate_sync 优雅停止
 *   read()                : 返回 u64 累计完成周期数, 同时刷新 poll 水位
 *   poll(POLLIN)          : 有新完成周期时可读
 *   mmap()                : 映射 DDR 环形缓冲(user_cached=1 时是 cacheable)
 *
 */

#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/init.h>
#include <linux/platform_device.h>
#include <linux/miscdevice.h>
#include <linux/of.h>
#include <linux/dma-mapping.h>
#include <linux/dmaengine.h>
#include <linux/wait.h>
#include <linux/sched.h>
#include <linux/fs.h>
#include <linux/uaccess.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/mutex.h>
#include <linux/ioctl.h>
#include <linux/poll.h>
#include <linux/mm.h>
#include <asm/memory.h>

/* ---------------- 可配置参数(module_param) ---------------- */

/* 单周期字节数 = fifo_to_axis 的 3072 字 TLAST 包(24576B=1024 条记录, 24 整数倍),
 * 必须与 RTL 一致: 3072 % 3 = 0 保证包边界=记录边界, 3072 % 8 = 0 保证 64B 对齐 */
static uint period_size = 24576;
module_param(period_size, uint, 0444);
MODULE_PARM_DESC(period_size, "bytes per period (=AXIS TLAST packet size, 24576)");

/* 周期数(即 BD 段数), 环形缓冲总长 = period_size * num_periods */
static uint num_periods = 128;
module_param(num_periods, uint, 0444);
MODULE_PARM_DESC(num_periods, "number of periods in the ring (default 128, 128MB total)");

/*
 * 用户态 mmap 的映射属性:
 *   1 = cacheable(写回) —— CPU 读环可以走 L2 行填充/突发, 实测比非 cache
 *       快约 3 倍(289 vs 100 MB/s memcpy); 代价是每个周期完成后驱动要把
 *       该周期的 cache 行 invalidate 一次(dma_sync_single_for_cpu)。
 *   0 = 旧行为(dma_mmap_coherent, 非 cache), 用户态直接读到 DMA 结果。
 */
static int user_cached = 1;
module_param(user_cached, int, 0644);
MODULE_PARM_DESC(user_cached, "map the ring into userspace as cacheable (1, default) or uncached (0)");

/* ---------------- ioctl 定义 ---------------- */

#define TLUDMA_MAGIC 'T'

#define TLUDMA_START    _IO(TLUDMA_MAGIC, 1)   /* 启动/重启 Cyclic 传输 */
#define TLUDMA_STOP     _IO(TLUDMA_MAGIC, 2)   /* 优雅停止             */
#define TLUDMA_GET_INFO _IOR(TLUDMA_MAGIC, 3, struct tludma_info)

struct tludma_info {
	__u32 period_size;   /* 单周期字节数   */
	__u32 num_periods;   /* 环内周期数     */
	__u32 buf_len;       /* 环形缓冲总字节 */
	__u32 reserved;
};

/* ---------------- 驱动私有数据 ---------------- */

struct tlu_dma_priv {
	struct device        *dev;
	struct dma_chan      *chan;          /* xilinx_dma 的 S2MM 通道 */
	void                 *vaddr;         /* 一致内存内核虚拟地址     */
	dma_addr_t            dma_addr;       /* 总线地址(供 DMA 用)     */
	size_t                buf_len;
	bool                  running;
	u64                   done_periods;   /* 回调累计的完成周期数     */
	u32                   period_idx;      /* 刚写满的周期在环内的下标 */
	bool                  user_cached;    /* 用户态映射是否 cacheable  */
	spinlock_t            cnt_lock;       /* 保护 done_periods       */
	wait_queue_head_t     wq;
	struct mutex          lock;           /* 串行化 ioctl            */
	struct miscdevice     misc;
};

/* 每个打开文件的私有数据: 记录该 fd 上次 read 到的周期水位 */
struct tlu_dma_fpriv {
	struct tlu_dma_priv *priv;
	u64                   last_seen;
};

/* ---------------- DMA 回调 ---------------- */

/*
 * 周期完成回调 —— 每个 period 写满(24576B, 即一个 TLAST 包)触发一次。
 * xilinx_dma 4.19 中该回调在 vchan tasklet 软中断上下文执行:
 *   - 不能睡眠; wake_up / 计数自增均安全。
 * 对应 PG021 p26: Cyclic 模式下 SG 引擎忽略 BD 的 Completed 位,
 * 软件无需 re-arm, 硬件自动沿环形链搬运。
 */
static void tlu_dma_callback(void *param)
{
	struct tlu_dma_priv *p = param;
	unsigned long flags;

	/*
	 * 用户态用 cacheable 映射时, DMA 直接写 DDR 留下的旧 cache 行必须先
	 * 作废, 否则用户态读到的还是上一轮的内容(现象: 每个周期的数据永远
	 * 不变)。顺序很重要: 先 invalidate, 再自增计数, 这样用户态看到
	 * done=N 时第 N 个周期已经可读。
	 */
	if (p->user_cached) {
		dma_sync_single_for_cpu(p->dev,
					p->dma_addr +
					(size_t)p->period_idx * period_size,
					period_size, DMA_FROM_DEVICE);
		if (++p->period_idx >= num_periods)
			p->period_idx = 0;
	}

	spin_lock_irqsave(&p->cnt_lock, flags);
	p->done_periods++;
	spin_unlock_irqrestore(&p->cnt_lock, flags);

	wake_up_interruptible(&p->wq);
}

/* ---------------- Cyclic 传输的启停 ---------------- */

static int tlu_dma_start(struct tlu_dma_priv *p)
{
	struct dma_async_tx_descriptor *tx;
	int ret = 0;

	mutex_lock(&p->lock);

	if (p->running) {
		ret = -EBUSY;
		goto out;
	}
	if (!p->chan || !p->vaddr) {
		ret = -ENODEV;
		goto out;
	}

	p->done_periods = 0;
	p->period_idx   = 0;

	/*
	 * dmaengine_prep_dma_cyclic:
	 *   xilinx_dma 内部按 num_periods 段构建 BD 环, 末段 next_desc 回指
	 *   首段 phys, 并置 DMACR 的 CYCLIC_BD_EN(bit4)。
	 *   注意: xilinx_dma 要求 DMACR.Cyclic 只能在通道 idle 时置位,
	 *   因此必须先 STOP(terminate) 再 START, 不允许运行中重启。
	 */
	tx = dmaengine_prep_dma_cyclic(p->chan, p->dma_addr, p->buf_len,
				       period_size, DMA_DEV_TO_MEM,
				       DMA_PREP_INTERRUPT);
	if (!tx) {
		dev_err(p->dev, "prep_dma_cyclic failed\n");
		ret = -EIO;
		goto out;
	}

	tx->callback        = tlu_dma_callback;
	tx->callback_param  = p;

	dmaengine_submit(tx);
	dma_async_issue_pending(p->chan);

	p->running = true;
	dev_info(p->dev, "cyclic DMA started: %u periods x %u bytes (%u KB)\n",
		 num_periods, period_size, (u32)(p->buf_len >> 10));

out:
	mutex_unlock(&p->lock);
	return ret;
}

/*
 * 优雅停止: dmaengine_terminate_sync 内部走 xilinx_dma_terminate_all ->
 * DMACR.RS=0(graceful stop, PG021 p26: 当前传输完成后停止并 flush),
 * 等待 Halted, 复位通道并清除 Cyclic 位 —— 满足 "重启前必须 idle" 的前提。
 */
static int tlu_dma_stop(struct tlu_dma_priv *p)
{
	int ret = 0;

	mutex_lock(&p->lock);

	if (!p->running) {
		ret = -EINVAL;
		goto out;
	}

	ret = dmaengine_terminate_sync(p->chan);
	if (ret)
		dev_warn(p->dev, "terminate_sync returned %d\n", ret);

	p->running = false;
	dev_info(p->dev, "cyclic DMA stopped, %llu periods done\n", p->done_periods);

out:
	mutex_unlock(&p->lock);
	return ret;
}

/* ---------------- 字符设备文件操作 ---------------- */

static int tlu_dma_open(struct inode *inode, struct file *filp)
{
	struct miscdevice *m = filp->private_data;
	struct tlu_dma_priv *p = container_of(m, struct tlu_dma_priv, misc);
	struct tlu_dma_fpriv *fp;

	/* 每次打开记录独立的水位, 支持多进程同时观察 */
	fp = kzalloc(sizeof(*fp), GFP_KERNEL);
	if (!fp)
		return -ENOMEM;
	fp->priv      = p;
	fp->last_seen = 0;
	filp->private_data = fp;

	return nonseekable_open(inode, filp);
}

static int tlu_dma_release(struct inode *inode, struct file *filp)
{
	struct tlu_dma_fpriv *fp = filp->private_data;

	kfree(fp);
	return 0;
}

/* read(): 拷出当前累计完成周期数(u64), 并把该 fd 的 poll 水平置为新值 */
static ssize_t tlu_dma_read(struct file *filp, char __user *ubuf,
			    size_t count, loff_t *ppos)
{
	struct tlu_dma_fpriv *fp = filp->private_data;
	struct tlu_dma_priv *p = fp->priv;
	u64 done;
	unsigned long flags;

	if (count < sizeof(u64))
		return -EINVAL;

	spin_lock_irqsave(&p->cnt_lock, flags);
	done = p->done_periods;
	spin_unlock_irqrestore(&p->cnt_lock, flags);

	if (copy_to_user(ubuf, &done, sizeof(u64)))
		return -EFAULT;

	fp->last_seen = done;
	return sizeof(u64);
}

static unsigned int tlu_dma_poll(struct file *filp, poll_table *wait)
{
	struct tlu_dma_fpriv *fp = filp->private_data;
	struct tlu_dma_priv *p = fp->priv;
	u64 done;
	unsigned long flags;

	poll_wait(filp, &p->wq, wait);

	spin_lock_irqsave(&p->cnt_lock, flags);
	done = p->done_periods;
	spin_unlock_irqrestore(&p->cnt_lock, flags);

	if (done != fp->last_seen)
		return POLLIN | POLLRDNORM;

	return 0;
}

/*
 * mmap(): 把 DMA 一致内存的 DDR 环形缓冲映射到用户态。
 * dma_mmap_coherent 保证非 cache 映射 —— 读到的即 DMA 刚写的,
 * 用户态无需任何 cache 刷新动作。
 * 限制: 必须整段映射(offset 0, 长度 == buf_len)。
 */
/*
 * mmap(): 把 DMA 环映射到用户态。
 *
 * user_cached=1(默认): 用 remap_pfn_range 给用户态一个普通的 cacheable
 *   映射(与 memset/memcpy 同样的写回属性)。这样做是安全的, 因为内核
 *   线性映射那一份是非 cache(dma_alloc_coherent 的 vmalloc 映射也没有
 *   cache 别名), 全系统针对这段物理内存只有用户态这一份 cache 映射,
 *   ARMv7 的 VIPT 别名问题不存在。每周期完成后由回调 invalidate。
 *
 * user_cached=0: 旧行为, dma_mmap_coherent 给非 cache 映射。
 *
 * Zynq 没有 IOMMU, dma_addr 就是物理地址, 直接用 __phys_to_pfn 取页帧。
 */
static int tlu_dma_mmap(struct file *filp, struct vm_area_struct *vma)
{
	struct tlu_dma_fpriv *fp = filp->private_data;
	struct tlu_dma_priv *p = fp->priv;

	if (vma->vm_pgoff != 0)
		return -EINVAL;

	if (vma->vm_end - vma->vm_start != p->buf_len)
		return -EINVAL;

	if (!p->user_cached)
		return dma_mmap_coherent(p->dev, vma, p->vaddr, p->dma_addr,
					 p->buf_len);

	vma->vm_page_prot = vm_get_page_prot(vma->vm_flags);
	return remap_pfn_range(vma, vma->vm_start,
			       __phys_to_pfn((phys_addr_t)p->dma_addr),
			       p->buf_len, vma->vm_page_prot);
}

static long tlu_dma_ioctl(struct file *filp, unsigned int cmd, unsigned long arg)
{
	struct tlu_dma_fpriv *fp = filp->private_data;
	struct tlu_dma_priv *p = fp->priv;
	struct tludma_info info;

	switch (cmd) {
	case TLUDMA_START:
		return tlu_dma_start(p);

	case TLUDMA_STOP:
		return tlu_dma_stop(p);

	case TLUDMA_GET_INFO:
		info.period_size = period_size;
		info.num_periods = num_periods;
		info.buf_len     = (u32)p->buf_len;
		info.reserved    = 0;
		if (copy_to_user((void __user *)arg, &info, sizeof(info)))
			return -EFAULT;
		return 0;

	default:
		return -ENOTTY;
	}
}

static const struct file_operations tlu_dma_fops = {
	.owner   = THIS_MODULE,
	.open    = tlu_dma_open,
	.release = tlu_dma_release,
	.read    = tlu_dma_read,
	.poll    = tlu_dma_poll,
	.mmap    = tlu_dma_mmap,
	.unlocked_ioctl = tlu_dma_ioctl,
	.llseek  = no_llseek,
};

/* ---------------- platform driver ---------------- */

static int tlu_dma_probe(struct platform_device *pdev)
{
	struct tlu_dma_priv *p;
	int ret;

	p = devm_kzalloc(&pdev->dev, sizeof(*p), GFP_KERNEL);
	if (!p)
		return -ENOMEM;

	p->dev = &pdev->dev;
	p->buf_len = (size_t)period_size * num_periods;
	p->user_cached = !!user_cached;
	spin_lock_init(&p->cnt_lock);
	mutex_init(&p->lock);
	init_waitqueue_head(&p->wq);
	platform_set_drvdata(pdev, p);

	/*
	 * 申请 "rx" 通道 —— 按 dma-names = "rx" 解析 tlu_dma_cyclic 节点的
	 * dmas = <&axi_dma_0 0> 属性, 返回 xilinx_dma 注册的 S2MM 通道。
	 * 若失败优先怀疑: CONFIG_XILINX_DMA 未开 / 设备树 dmas 属性缺失。
	 */
	p->chan = dma_request_chan(p->dev, "rx");
	if (IS_ERR(p->chan)) {
		ret = PTR_ERR(p->chan);
		dev_err(p->dev, "dma_request_chan(rx) failed: %d "
			"(check CONFIG_XILINX_DMA and DT 'dmas' property)\n", ret);
		return ret;
	}

	/*
	 * 一致(非 cache)内存环形缓冲, 大块走 CMA(默认环 6MB, Zynq 默认
	 * CMA 16MB 足够; 更大可 bootargs 加 cma=64M, 上限见使用指南)。
	 */
	p->vaddr = dmam_alloc_coherent(p->dev, p->buf_len, &p->dma_addr,
				       GFP_KERNEL);
	if (!p->vaddr) {
		dev_err(p->dev, "dmam_alloc_coherent(%zu) failed\n", p->buf_len);
		dma_release_channel(p->chan);
		return -ENOMEM;
	}
	memset(p->vaddr, 0, p->buf_len);

	/* misc 字符设备 -> /dev/tlu_dma */
	p->misc.minor = MISC_DYNAMIC_MINOR;
	p->misc.name  = "tlu_dma";
	p->misc.fops  = &tlu_dma_fops;
	p->misc.parent = p->dev;

	ret = misc_register(&p->misc);
	if (ret) {
		dev_err(p->dev, "misc_register failed: %d\n", ret);
		dma_release_channel(p->chan);
		return ret;
	}

	dev_info(p->dev,
		 "TLU cyclic DMA ready: %u x %u bytes ring @ %pad (dma), %u KB, userspace mmap %s\n",
		 num_periods, period_size, &p->dma_addr, (u32)(p->buf_len >> 10),
		 p->user_cached ? "cacheable" : "uncached");

	return 0;
}

static int tlu_dma_remove(struct platform_device *pdev)
{
	struct tlu_dma_priv *p = platform_get_drvdata(pdev);

	if (p->running)
		dmaengine_terminate_sync(p->chan);

	misc_deregister(&p->misc);
	dma_release_channel(p->chan);
	/* vaddr 由 dmam_ 自动释放 */

	return 0;
}

static const struct of_device_id tlu_dma_of_match[] = {
	{ .compatible = "tlu,dma-cyclic" },
	{ }
};
MODULE_DEVICE_TABLE(of, tlu_dma_of_match);

static struct platform_driver tlu_dma_cyclic_driver = {
	.probe  = tlu_dma_probe,
	.remove = tlu_dma_remove,
	.driver = {
		.name           = "tlu_dma_cyclic",
		.of_match_table = tlu_dma_of_match,
	},
};

module_platform_driver(tlu_dma_cyclic_driver);

MODULE_AUTHOR("TLU project");
MODULE_DESCRIPTION("TLU Cyclic BD ring DMA driver (dmaengine client for AXI DMA S2MM)");
MODULE_LICENSE("GPL v2");