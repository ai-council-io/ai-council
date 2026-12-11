using System;

namespace Shop.Models;

public class Order
{
    public int Id { get; set; }
    public int UserId { get; set; }
    public decimal Total { get; set; }
    public bool IsPaid { get; set; }
    public User? User { get; set; }
}
