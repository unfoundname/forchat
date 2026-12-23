# 片单前端数据合约

仅写 catalog.js。暴露 window.createCatalog(items)，返回 {query,get,featured,top}。每条是 {id,title,creator,category,views,featured}。query({q="",category="all",page=1,size=4}={}) 返回 {items,total,pages}，按原次序分页。q 去除两端空格，标题和作者不区分大小写匹配。pages 允许 0。get(id) 返回对象或 null。featured() 返回精选数组。top(count=4) 按 views 降序返回数组，不能改变调用方数据。
