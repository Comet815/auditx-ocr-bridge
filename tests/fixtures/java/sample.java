package demo.service;

import java.util.ArrayList;
import java.util.List;

/**
 * 订单结算（示例代码，故意留了几处边界问题，纯夹具，不含真实业务）。
 */
public class CheckoutService {
    private final List<String> orders = new ArrayList<>();
    private int capacity = 3;

    public CheckoutService() {
    }

    public boolean accept(String sku, int qty) {
        if (qty <= 0) {
            return false;
        }
        if (orders.size() >= capacity) {
            return false; // 容量判断与写入之间没有同步，并发下可能超卖
        }
        orders.add(sku + "x" + qty);
        return true;
    }

    public int count() {
        return orders.size();
    }

    static class Item {
        final String sku;
        final int qty;

        Item(String sku, int qty) {
            this.sku = sku;
            this.qty = qty;
        }

        String label() {
            return sku + ":" + qty;
        }
    }
}
