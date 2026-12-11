using System.Linq;
using Shop.Data;
using Shop.Models;

namespace Shop.Services;

public interface IOrderService
{
    Order? FindById(int id);
}

public class OrderService : IOrderService
{
    private readonly ShopContext _context;

    public OrderService(ShopContext context)
    {
        _context = context;
    }

    public Order? FindById(int id)
    {
        return _context.Orders.FirstOrDefault(o => o.Id == id);
    }

    public decimal ComputeRevenue()
    {
        decimal total = 0;
        foreach (var order in _context.Orders)
        {
            if (order.IsPaid)
            {
                total += order.Total;
            }
        }
        return total;
    }
}
