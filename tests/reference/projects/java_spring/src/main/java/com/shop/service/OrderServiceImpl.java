package com.shop.service;

import java.math.BigDecimal;
import java.util.List;

import org.springframework.stereotype.Service;

import com.shop.model.Order;

@Service
public class OrderServiceImpl implements OrderService {

    @Override
    public BigDecimal computeRevenue(List<Order> orders) {
        BigDecimal total = BigDecimal.ZERO;
        for (Order order : orders) {
            if (order.getTotal() != null) {
                total = total.add(order.getTotal());
            }
        }
        return total;
    }
}
